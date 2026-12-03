# SmartGate

SmartGate is an IoT smart access control and video surveillance system that combines facial recognition with user-specific PIN verification. 
Instead of relying on a single shared passcode for everyone, SmartGate identifies who is standing at the gate using an ESP32-CAM and a Python server running DeepFace, then automatically tells an ESP32-C6 controller which user's PIN to expect on the keypad. It also features presence-based wake-up, automatic motion/face video recording, and a password-protected web dashboard for live viewing and playback.

## How It Works

1. Presence Wake-Up: When someone approaches within `100 cm`, the ultrasonic sensor wakes the ESP32-C6 from standby, powers on the LCD screen, and enables the ESP32-CAM.
2. Facial Recognition: The Python server pulls the live MJPEG stream from the ESP32-CAM and analyzes frames once per second using DeepFace (`SFace` model).
3. Dynamic PIN Assignment: Once a face matches a photo in `authorized_faces/`, Python notifies the ESP32-C6 via HTTP (`GET /set_user?name=<User>`). The LCD greets the user by name and expects their personal 4-digit PIN.
4. Access & Recording: Entering the correct PIN opens the servo-controlled gate for 5 seconds. Meanwhile, any detected face (authorized or unknown) triggers a 10-second `.mp4` recording saved locally.
5. Auto-Standby: If no one is detected near the gate for 10 seconds, the system locks up, turns off the LCD and camera, and returns to standby.
