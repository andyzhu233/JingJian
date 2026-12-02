"""Local inference and framing for the studio mode."""
from PIL import Image

from imaging import cutout
from studio_relight import WEIGHTS, relight

COLORS = {"blue":"#468cd8","white":"#ffffff"}
LEGACY_COLORS = {"纯净影棚蓝色":"blue","纯白色":"white"}
WIDTH,HEIGHT = 450,630

def model_ready():
    return WEIGHTS.is_file()

def make_studio(photo,face,*,background):
    background=LEGACY_COLORS.get(background,background)
    if background not in COLORS:
        raise ValueError("无效棚拍底色。")
    color=COLORS[background]
    person,alpha=cutout(photo)
    corrected,_=relight(person,face)
    composed=Image.composite(corrected,Image.new("RGB",photo.size,color),alpha)
    x,y,fw,fh=face
    height=fh*2.28
    width=height*WIDTH/HEIGHT
    left=x+fw*.5-width*.5
    top=y+fh*.48-height*.43
    return composed.transform((WIDTH,HEIGHT),Image.Transform.EXTENT,
        (left,top,left+width,top+height),Image.Resampling.BICUBIC,fillcolor=color)
