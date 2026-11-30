import os
import time
import hmac
import threading
import unicodedata
from collections import deque
from datetime import datetime
import cv2
from flask import Flask, Response, request, render_template, send_from_directory
from deepface import DeepFace

app = Flask(__name__)

# --- CONFIGURAÇÕES DE REDE (Ajusta conforme os IPs atribuídos pelo ESP32-C6) ---
ESP32_CAM_URL = "http://192.168.4.2:81/stream"  # IP do ESP32-CAM na rede do C6

PASTA_ROSTOS = "rostos_autorizados"
PASTA_VIDEOS = "videos"
os.makedirs(PASTA_ROSTOS, exist_ok=True)
os.makedirs(PASTA_VIDEOS, exist_ok=True)

# --- AUTENTICAÇÃO DO SITE (define VIGILANTE_PASS antes de arrancar) ---
USER_WEB = os.environ.get("VIGILANTE_USER", "admin")
PASS_WEB = os.environ.get("VIGILANTE_PASS")

# --- VARIÁVEIS PARTILHADAS ENTRE THREADS ---
frame_atual = None
jpeg_atual = None                 # frame já codificado, partilhado por todos os clientes
lock_frame = threading.Lock()

lock_estado = threading.Lock()    # protege as 3 variáveis abaixo
pessoa_detetada = "Nenhum rosto"
gravando_ate = 0
video_em_gravacao = None          # nome do ficheiro que está a ser escrito agora


def sem_acentos(texto):
    """cv2.putText só desenha ASCII, por isso removemos os acentos."""
    normalizado = unicodedata.normalize("NFKD", texto)
    return normalizado.encode("ascii", "ignore").decode("ascii")


def thread_captura_e_gravacao():
    """Lê continuamente o stream do ESP32-CAM e gere a gravação de vídeos."""
    global frame_atual, jpeg_atual, video_em_gravacao

    cap = cv2.VideoCapture(ESP32_CAM_URL)
    writer = None
    tamanho_writer = None
    tempos = deque(maxlen=30)       # para estimar o FPS real do stream
    proxima_tentativa_writer = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            print("[CÂMARA] A tentar reconectar ao ESP32-CAM...")
            # Fecha a gravação em curso para o ficheiro não ficar aberto
            if writer is not None:
                writer.release()
                writer = None
                with lock_estado:
                    video_em_gravacao = None
                print("[GRAVAÇÃO] Ficheiro guardado (stream interrompido).")
            cap.release()
            time.sleep(2)
            cap = cv2.VideoCapture(ESP32_CAM_URL)
            tempos.clear()
            continue

        agora = time.time()
        tempos.append(agora)

        with lock_estado:
            estado = pessoa_detetada
            ate = gravando_ate

        # Desenha o estado atual no vídeo
        texto = f"Estado: {sem_acentos(estado)}"
        cor = (0, 255, 0) if estado not in ["Nenhum rosto", "Desconhecido"] else (0, 165, 255)
        cv2.putText(frame, texto, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, cor, 2)

        if agora < ate:
            if writer is None and agora >= proxima_tentativa_writer:
                nome_ficheiro = datetime.now().strftime("visita_%Y-%m-%d_%H-%M-%S.mp4")
                caminho = os.path.join(PASTA_VIDEOS, nome_ficheiro)
                altura, largura, _ = frame.shape

                # FPS real estimado a partir dos últimos frames (15 se ainda não há dados)
                fps = 15.0
                if len(tempos) > 5 and tempos[-1] > tempos[0]:
                    fps = (len(tempos) - 1) / (tempos[-1] - tempos[0])
                    fps = max(1.0, min(fps, 30.0))

                # H.264 (avc1) reproduz nos browsers; mp4v é o fallback
                for codec in ("avc1", "mp4v"):
                    w = cv2.VideoWriter(caminho, cv2.VideoWriter_fourcc(*codec), fps, (largura, altura))
                    if w.isOpened():
                        writer = w
                        print(f"[GRAVAÇÃO] Iniciada: {nome_ficheiro} ({codec}, {fps:.1f} fps)")
                        break
                    w.release()

                if writer is None:
                    print("[GRAVAÇÃO] Erro: não foi possível abrir o VideoWriter.")
                    proxima_tentativa_writer = agora + 5
                else:
                    tamanho_writer = (largura, altura)
                    with lock_estado:
                        video_em_gravacao = nome_ficheiro

            if writer is not None:
                if (frame.shape[1], frame.shape[0]) != tamanho_writer:
                    writer.write(cv2.resize(frame, tamanho_writer))
                else:
                    writer.write(frame)
        else:
            if writer is not None:
                writer.release()
                writer = None
                with lock_estado:
                    video_em_gravacao = None
                print("[GRAVAÇÃO] Ficheiro guardado na pasta videos/.")

        # Codifica o JPEG uma única vez, fora do lock
        ok, buffer = cv2.imencode(".jpg", frame)
        with lock_frame:
            frame_atual = frame.copy()
            if ok:
                jpeg_atual = buffer.tobytes()


def thread_reconhecimento_facial():
    """Analisa periodicamente o frame atual com o DeepFace."""
    global pessoa_detetada, gravando_ate

    while True:
        time.sleep(1.0)  # Analisa 1 vez por segundo para não sobrecarregar o PC

        # Verifica se existem fotos na pasta de autorizados
        fotos = [f for f in os.listdir(PASTA_ROSTOS) if f.lower().endswith((".jpg", ".jpeg", ".png"))]
        if not fotos:
            continue

        with lock_frame:
            if frame_atual is None:
                continue
            img_analise = frame_atual.copy()

        try:
            # Primeiro confirma que há rostos no frame (separa "sem rosto" de erros na base de fotos)
            altura, largura = img_analise.shape[:2]
            rostos = DeepFace.extract_faces(
                img_path=img_analise,
                detector_backend="opencv",
                enforce_detection=False
            )
            # Sem rosto, o DeepFace devolve a imagem inteira como "rosto"
            rostos = [r for r in rostos
                      if not (r["facial_area"]["w"] >= largura and r["facial_area"]["h"] >= altura)]
            if not rostos:
                with lock_estado:
                    pessoa_detetada = "Nenhum rosto"
                continue

            resultados = DeepFace.find(
                img_path=img_analise,
                db_path=PASTA_ROSTOS,
                model_name="SFace",           # Modelo leve e rápido em CPU
                detector_backend="opencv",    # Detetor rápido
                enforce_detection=True,
                silent=True
            )

            # Um DataFrame por rosto no frame: percorre todos
            nomes = []
            for df in resultados:
                if not df.empty:
                    caminho_match = df.iloc[0]["identity"]
                    nomes.append(os.path.splitext(os.path.basename(caminho_match))[0])
            nomes = list(dict.fromkeys(nomes))  # sem repetidos, mantém a ordem

            with lock_estado:
                if nomes:
                    pessoa_detetada = "Autorizado: " + ", ".join(nomes)
                else:
                    pessoa_detetada = "Desconhecido"
                gravando_ate = time.time() + 10  # Grava autorizados e desconhecidos

        except ValueError as e:
            # Já sabemos que há rostos no frame, logo o problema está na base de fotos
            print(f"[DEEPFACE] Erro (verifica se todas as fotos de {PASTA_ROSTOS}/ têm um rosto visível): {e}")
        except Exception as e:
            print(f"[DEEPFACE] Erro na análise: {e}")


def gerar_stream_web():
    """Envia para o site os frames MJPEG já codificados."""
    ultimo = None
    while True:
        with lock_frame:
            jpeg = jpeg_atual
        if jpeg is None or jpeg is ultimo:
            time.sleep(0.05)
            continue
        ultimo = jpeg

        yield (b"--frame\r\n"
               b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n")
        time.sleep(0.04)

# --- AUTENTICAÇÃO (HTTP Basic) ---

@app.before_request
def exigir_autenticacao():
    auth = request.authorization
    if auth:
        user_ok = hmac.compare_digest((auth.username or "").encode(), USER_WEB.encode())
        pass_ok = hmac.compare_digest((auth.password or "").encode(), PASS_WEB.encode())
        if user_ok and pass_ok:
            return None
    return Response("Autenticação necessária.", 401,
                    {"WWW-Authenticate": 'Basic realm="Vigilante"'})

# --- ROTAS DO SITE (FLASK) ---

@app.route("/")
def index():
    with lock_estado:
        em_curso = video_em_gravacao
    # Só vídeos .mp4 e sem o ficheiro que ainda está a ser gravado
    lista_videos = sorted(
        (v for v in os.listdir(PASTA_VIDEOS) if v.lower().endswith(".mp4") and v != em_curso),
        reverse=True
    )
    return render_template("index.html", videos=lista_videos)

@app.route("/video_feed")
def video_feed():
    return Response(gerar_stream_web(), mimetype="multipart/x-mixed-replace; boundary=frame")

@app.route("/videos/<path:nome_ficheiro>")
def descarregar_video(nome_ficheiro):
    return send_from_directory(PASTA_VIDEOS, nome_ficheiro)

if __name__ == "__main__":
    if not PASS_WEB:
        raise SystemExit("Define a variável de ambiente VIGILANTE_PASS antes de arrancar "
                         "(opcional: VIGILANTE_USER, por omissão 'admin').")
    # Inicia as threads em segundo plano antes de arrancar o site
    t1 = threading.Thread(target=thread_captura_e_gravacao, daemon=True)
    t2 = threading.Thread(target=thread_reconhecimento_facial, daemon=True)
    t1.start()
    t2.start()
    # Corre o site na porta 5000 acessível na rede local (agora protegido por password)
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
