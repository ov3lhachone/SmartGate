#py -3.12 -m venv .venv
#Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
#.\.venv\Scripts\Activate.ps1

import os
import time
import hmac
import threading
from collections import deque
from datetime import datetime
import cv2
from flask import Flask, Response, request, render_template, send_from_directory
from deepface import DeepFace
import urllib.request
import urllib.parse

ESP32_C6_URL = "http://192.168.4.1"  # Default SoftAP IP of the ESP32-C6
app = Flask(__name__)

# --- NETWORK SETTINGS (Adjust according to the IPs assigned by the ESP32-C6) ---
ESP32_CAM_URL = "http://192.168.4.2:81/stream"  # ESP32-CAM IP on the C6 network

AUTHORIZED_FACES_DIR = "authorized_faces"
VIDEOS_DIR = "videos"
os.makedirs(AUTHORIZED_FACES_DIR, exist_ok=True)
os.makedirs(VIDEOS_DIR, exist_ok=True)

# --- WEB AUTHENTICATION (set VIGILANTE_PASS before starting) ---
WEB_USER = os.environ.get("VIGILANTE_USER", "admin")
WEB_PASS = os.environ.get("VIGILANTE_PASS","admin")

# --- SHARED VARIABLES BETWEEN THREADS ---
current_frame = None
current_jpeg = None               # pre-encoded frame shared across all clients
frame_lock = threading.Lock()

state_lock = threading.Lock()     # protects the 3 variables below
detected_person = "No face"
recording_until = 0
recording_video = None            # filename currently being written

def capture_and_record_thread():
    """Continuously reads the ESP32-CAM stream and manages video recording."""
    global current_frame, current_jpeg, recording_video

    cap = cv2.VideoCapture(ESP32_CAM_URL)
    writer = None
    writer_size = None
    timestamps = deque(maxlen=30)  # to estimate the stream's actual FPS
    next_writer_attempt = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            print("[CAMERA] Attempting to reconnect to ESP32-CAM...")
            # Close ongoing recording so the file isn't left open
            if writer is not None:
                writer.release()
                writer = None
                with state_lock:
                    recording_video = None
                print("[RECORDING] File saved (stream interrupted).")
            cap.release()
            time.sleep(2)
            cap = cv2.VideoCapture(ESP32_CAM_URL)
            timestamps.clear()
            continue

        now = time.time()
        timestamps.append(now)

        with state_lock:
            status = detected_person
            until = recording_until

        # Draw current status onto the video
        text = f"Status: {status}"
        color = (0, 255, 0) if status not in ["No face", "Unknown"] else (0, 165, 255)
        cv2.putText(frame, text, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)

        if now < until:
            if writer is None and now >= next_writer_attempt:
                filename = datetime.now().strftime("visit_%Y-%m-%d_%H-%M-%S.mp4")
                filepath = os.path.join(VIDEOS_DIR, filename)
                height, width, _ = frame.shape

                # Actual FPS estimated from recent frames (defaults to 15 if insufficient data)
                fps = 15.0
                if len(timestamps) > 5 and timestamps[-1] > timestamps[0]:
                    fps = (len(timestamps) - 1) / (timestamps[-1] - timestamps[0])
                    fps = max(1.0, min(fps, 30.0))

                # H.264 (avc1) plays in browsers; mp4v is the fallback
                for codec in ("avc1", "mp4v"):
                    w = cv2.VideoWriter(filepath, cv2.VideoWriter_fourcc(*codec), fps, (width, height))
                    if w.isOpened():
                        writer = w
                        print(f"[RECORDING] Started: {filename} ({codec}, {fps:.1f} fps)")
                        break
                    w.release()

                if writer is None:
                    print("[RECORDING] Error: could not open VideoWriter.")
                    next_writer_attempt = now + 5
                else:
                    writer_size = (width, height)
                    with state_lock:
                        recording_video = filename

            if writer is not None:
                if (frame.shape[1], frame.shape[0]) != writer_size:
                    writer.write(cv2.resize(frame, writer_size))
                else:
                    writer.write(frame)
        else:
            if writer is not None:
                writer.release()
                writer = None
                with state_lock:
                    recording_video = None
                print(f"[RECORDING] File saved in {VIDEOS_DIR}/.")

        # Encode JPEG once, outside the lock
        ok, buffer = cv2.imencode(".jpg", frame)
        with frame_lock:
            current_frame = frame.copy()
            if ok:
                current_jpeg = buffer.tobytes()

last_esp_sent = ("", 0)

def notify_esp32_c6(user_name):
    """Sends the recognized user's name to the ESP32-C6 via HTTP GET."""
    global last_esp_sent
    now = time.time()
    # Avoid spamming the ESP32 every second for the same user (wait 3s between updates)
    if last_esp_sent[0] == user_name and (now - last_esp_sent[1]) < 3.0:
        return
    last_esp_sent = (user_name, now)

    try:
        query = urllib.parse.urlencode({"name": user_name})
        url = f"{ESP32_C6_URL}/set_user?{query}"
        urllib.request.urlopen(url, timeout=1.0)
        print(f"[ESP32-C6] Sent authorized user: {user_name}")
    except Exception as e:
        print(f"[ESP32-C6] Failed to notify C6: {e}")

def face_recognition_thread():
    """Periodically analyzes the current frame with DeepFace."""
    global detected_person, recording_until

    while True:
        time.sleep(1.0)  # Analyze once per second to avoid overloading the CPU

        # Check if there are photos in the authorized directory
        photos = [f for f in os.listdir(AUTHORIZED_FACES_DIR) if f.lower().endswith((".jpg", ".jpeg", ".png"))]
        if not photos:
            continue

        with frame_lock:
            if current_frame is None:
                continue
            analysis_img = current_frame.copy()

        try:
            # First confirm there are faces in the frame (separates "no face" from photo database errors)
            height, width = analysis_img.shape[:2]
            faces = DeepFace.extract_faces(
                img_path=analysis_img,
                detector_backend="opencv",
                enforce_detection=False
            )
            # When no face is present, DeepFace returns the entire image as a "face"
            faces = [f for f in faces
                     if not (f["facial_area"]["w"] >= width and f["facial_area"]["h"] >= height)]
            if not faces:
                with state_lock:
                    detected_person = "No face"
                continue

            results = DeepFace.find(
                img_path=analysis_img,
                db_path=AUTHORIZED_FACES_DIR,
                model_name="SFace",           # Lightweight, fast CPU model
                detector_backend="opencv",    # Fast detector
                enforce_detection=True,
                silent=True
            )

            # One DataFrame per face in the frame: iterate through all
            names = []
            for df in results:
                if not df.empty:
                    match_path = df.iloc[0]["identity"]
                    names.append(os.path.splitext(os.path.basename(match_path))[0])
            names = list(dict.fromkeys(names))  # remove duplicates while preserving order

            with state_lock:
                if names:
                    detected_person = "Authorized: " + ", ".join(names)
                else:
                    detected_person = "Unknown"
                recording_until = time.time() + 10  # Record both authorized and unknown individuals

            # Notify the ESP32-C6 with the first recognized face
            if names:
                threading.Thread(target=notify_esp32_c6, args=(names[0],), daemon=True).start()

        except ValueError as e:
            # We already know there are faces in the frame, so the issue is in the photo database
            print(f"[DEEPFACE] Error (check if all photos in {AUTHORIZED_FACES_DIR}/ contain a visible face): {e}")
        except Exception as e:
            print(f"[DEEPFACE] Analysis error: {e}")


def generate_web_stream():
    """Streams pre-encoded MJPEG frames to the website."""
    last_jpeg = None
    while True:
        with frame_lock:
            jpeg = current_jpeg
        if jpeg is None or jpeg is last_jpeg:
            time.sleep(0.05)
            continue
        last_jpeg = jpeg

        yield (b"--frame\r\n"
               b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n")
        time.sleep(0.04)

# --- AUTHENTICATION (HTTP Basic) ---

@app.before_request
def require_authentication():
    auth = request.authorization
    if auth:
        user_ok = hmac.compare_digest((auth.username or "").encode(), WEB_USER.encode())
        pass_ok = hmac.compare_digest((auth.password or "").encode(), WEB_PASS.encode())
        if user_ok and pass_ok:
            return None
    return Response("Authentication required.", 401,
                    {"WWW-Authenticate": 'Basic realm="Vigilante"'})

# --- WEBSITE ROUTES (FLASK) ---

@app.route("/")
def index():
    with state_lock:
        in_progress = recording_video
    # Only .mp4 videos, excluding the file currently being recorded
    video_list = sorted(
        (v for v in os.listdir(VIDEOS_DIR) if v.lower().endswith(".mp4") and v != in_progress),
        reverse=True
    )
    return render_template("index.html", videos=video_list)

@app.route("/video_feed")
def video_feed():
    return Response(generate_web_stream(), mimetype="multipart/x-mixed-replace; boundary=frame")

@app.route("/videos/<path:filename>")
def download_video(filename):
    return send_from_directory(VIDEOS_DIR, filename)

if __name__ == "__main__":
    if not WEB_PASS:
        raise SystemExit("Set the VIGILANTE_PASS environment variable before starting "
                         "(optional: VIGILANTE_USER, defaults to 'admin').")
    # Start background threads before launching the web server
    t1 = threading.Thread(target=capture_and_record_thread, daemon=True)
    t2 = threading.Thread(target=face_recognition_thread, daemon=True)
    t1.start()
    t2.start()
    # Run the site on port 5000 accessible on the local network (now password-protected)
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)