"""Share the local ID pipeline between the FastAPI preview and final export."""
import sys
from io import BytesIO
from threading import Lock

from .config import ROOT

_lock = Lock()


def compose(data, params):
    with _lock:
        if str(ROOT) not in sys.path:
            sys.path.append(str(ROOT))
        from imaging import load_photo, id_photo

        photo, face = load_photo(data, retry_dark=True)
        options = dict(params["studio"], w=params["width"], h=params["height"],
                       color=params["background"])
        return id_photo(photo, face, options)


def preview(data, params):
    image = compose(data, params)
    image.thumbnail((540, 720))
    with BytesIO() as output:
        image.save(output, "JPEG", quality=91)
        return output.getvalue(), image.info.get("framing_warning", "")
