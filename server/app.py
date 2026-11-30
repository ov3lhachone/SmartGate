import os
import time
import threading
from datetime import datetime
import cv2
import requests
from flask import Flask, Response, render_template, send_from_directory, redirect, url_for
from deepface import DeepFace

app = Flask(__name__)

# --- CONFIGURAÇÕES DE REDE (Ajusta conforme os IPs atribuídos pelo ESP32-C6) ---
ESP32_CAM_URL = "http://192.168.4.2:81/stream"  # IP do ESP32-CAM na rede do C6
ESP32_C6_URL = "http://192.168.4.1"             # IP padrão do ESP32-C6 em modo SoftAP

PASTA_ROSTOS = "rostos_autorizados"
PASTA_VIDEOS = "videos"
os.makedirs(PASTA_ROSTOS, exist_ok=True)
os.makedirs(PASTA_VIDEOS, exist_ok=True)

# --- VARIÁVEIS PARTILHADAS ENTRE THREADS ---
frame_atual = None
lock_frame = threading.Lock()
pessoa_detetada = "Nenhum rosto"
gravando_ate = 0
ultimo_desbloqueio = 0

def thread_captura_e_gravacao():
    """Lê continuamente o stream do ESP32-CAM e gere a gravação de vídeos."""
    global frame_atual, gravando_ate

    cap = cv2.VideoCapture(ESP32_CAM_URL)
    writer = None

    while True:
        ret, frame = cap.read()
        if not ret:
            print("[CÂMARA] A tentar reconectar ao ESP32-CAM...")
            time.sleep(2)
            cap = cv2.VideoCapture(ESP32_CAM_URL)
            continue

        # Desenha o estado atual no vídeo
        texto = f"Estado: {pessoa_detetada}"
        cor = (0, 255, 0) if pessoa_detetada not in ["Nenhum rosto", "Desconhecido"] else (0, 165, 255)
        cv2.putText(frame, texto, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, cor, 2)

        agora = time.time()
        if agora < gravando_ate:
            cv2.circle(frame, (frame.shape[1] - 30, 30), 10, (0, 0, 255), -1)  # Ponto vermelho REC
            if writer is None:
                nome_ficheiro = datetime.now().strftime("visita_%Y-%m-%d_%H-%M-%S.mp4")
                caminho = os.path.join(PASTA_VIDEOS, nome_ficheiro)
                altura, largura, _ = frame.shape
                # Codec mp4v para gravação direta em MP4
                fourcc = cv2.VideoWriter_fourcc(*"mp4v")
                writer = cv2.VideoWriter(caminho, fourcc, 15.0, (largura, altura))
                print(f"[GRAVAÇÃO] Iniciada: {nome_ficheiro}")
            writer.write(frame)
        else:
            if writer is not None:
                writer.release()
                writer = None
                print("[GRAVAÇÃO] Ficheiro guardado na pasta videos/.")

        with lock_frame:
            frame_atual = frame.copy()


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
            resultados = DeepFace.find(
                img_path=img_analise,
                db_path=PASTA_ROSTOS,
                model_name="SFace",           # Modelo leve e rápido em CPU
                detector_backend="opencv",    # Detetor rápido
                enforce_detection=True,
                silent=True
            )

            if len(resultados) > 0 and not resultados[0].empty:
                # Extrai o nome do ficheiro da foto correspondente
                caminho_match = resultados[0].iloc[0]["identity"]
                nome = os.path.splitext(os.path.basename(caminho_match))[0]
                pessoa_detetada = f"Autorizado: {nome}"
                gravando_ate = time.time() + 10  # Grava durante 10 segundos
            else:
                pessoa_detetada = "Desconhecido"
                gravando_ate = time.time() + 10  # Grava também visitantes desconhecidos

        except ValueError:
            # Ocorre normalmente quando não há nenhum rosto na imagem
            pessoa_detetada = "Nenhum rosto"
        except Exception as e:
            print(f"[DEEPFACE] Erro na análise: {e}")

def gerar_stream_web():
    """Converte os frames OpenCV para MJPEG para mostrar no site."""
    while True:
        with lock_frame:
            if frame_atual is None:
                time.sleep(0.05)
                continue
            ret, buffer = cv2.imencode(".jpg", frame_atual)
            frame_bytes = buffer.tobytes()

        yield (b"--frame\r\n"
               b"Content-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n")
        time.sleep(0.04)

# --- ROTAS DO SITE (FLASK) ---

@app.route("/")
def index():
    lista_videos = sorted(os.listdir(PASTA_VIDEOS), reverse=True)
    return render_template("index.html", videos=lista_videos)

@app.route("/video_feed")
def video_feed():
    return Response(gerar_stream_web(), mimetype="multipart/x-mixed-replace; boundary=frame")

@app.route("/videos/<path:nome_ficheiro>")
def descarregar_video(nome_ficheiro):
    return send_from_directory(PASTA_VIDEOS, nome_ficheiro)

if __name__ == "__main__":
    # Inicia as threads em segundo plano antes de arrancar o site
    t1 = threading.Thread(target=thread_captura_e_gravacao, daemon=True)
    t2 = threading.Thread(target=thread_reconhecimento_facial, daemon=True)
    t1.start()
    t2.start()
    # Corre o site na porta 5000 acessível na rede local
    app.run(host="0.0.0.0", port=5000, debug=False)