import os, threading, time, webbrowser, urllib.request
from pathlib import Path
import subprocess, sys

URL=f"http://127.0.0.1:{int(os.environ.get('PHOTO_PORT',8766))}/"
def ready():
    try:
        with urllib.request.urlopen(URL,timeout=1) as r:
            return "镜间".encode() in r.read(16000)
    except OSError:return False

if __name__=="__main__":
    if ready():webbrowser.open(URL)
    else:
        def open_when_ready():
            for _ in range(90):
                if ready():webbrowser.open(URL);return
                time.sleep(1)
        threading.Thread(target=open_when_ready,daemon=True).start()
        sys.exit(subprocess.call([sys.executable,str(Path(__file__).with_name("app.py"))]))
