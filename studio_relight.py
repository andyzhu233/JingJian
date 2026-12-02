"""The trained local portrait relighting network used by the studio."""
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
WEIGHTS = ROOT / "models" / "studio-relight.npz"
SIDE = 24
GRID = np.linspace(-1, 1, SIDE, dtype=np.float32)
X, Y = np.meshgrid(GRID, GRID)
OVAL = (X/.86)**2 + (Y/.89)**2 <= 1
XY = np.stack((X[OVAL],Y[OVAL]),axis=1)
XY /= (XY**2).sum(axis=0,keepdims=True)

def describe(samples):
    pixels = samples[:,OVAL,:]
    logs = np.log(np.maximum(pixels,.018))
    quantiles = np.quantile(logs,[.1,.35,.6,.85],axis=1).transpose(1,0,2).reshape(len(samples),-1)
    gradient = np.einsum("npc,pa->nca",logs,XY).reshape(len(samples),-1)
    clipped = (pixels>=.995).mean(axis=1)
    return np.concatenate((quantiles,gradient,clipped),axis=1).astype(np.float32)

def predict(d, params):
    x = (d-params["mean"])/params["scale"]
    hidden = np.tanh(x @ params["w1"] + params["b1"])
    return hidden @ params["w2"] + params["b2"]

@lru_cache(maxsize=1)
def load():
    if not WEIGHTS.is_file():
        raise ValueError("本地棚拍模型尚未训练。请先运行 train_relight.py。")
    with np.load(WEIGHTS,allow_pickle=False) as saved:
        params={k:saved[k].astype(np.float32) for k in ("mean","scale","w1","b1","w2","b2")}
    if params["w2"].shape[1]!=5 or not all(np.isfinite(x).all() for x in params.values()):
        raise ValueError("棚拍模型权重无效。")
    return params

def correct_patch(rgb, values, xx=X, yy=Y):
    p=values.reshape(-1,1,1,5)
    e,r,b,gx,gy=np.moveaxis(p,-1,0)
    lighting=e + gx*xx + gy*yy
    chroma=np.stack((r[:,0,0],np.zeros(len(r),np.float32),b[:,0,0]),axis=-1)
    factor=np.exp(lighting[...,None]+chroma[:,None,None,:])
    return np.clip(rgb/factor,0,1)

def limit_correction(values):
    return np.clip(values,[-.52,-.19,-.20,-.23,-.23],[.34,.19,.20,.23,.23]).astype(np.float32)*.80

def relight(image, face):
    x,y,w,h=face
    face_pixels=image.crop((x,y,x+w,y+h)).resize((SIDE,SIDE),Image.Resampling.LANCZOS)
    patch=np.asarray(face_pixels,dtype=np.float32)[None]/255
    params=limit_correction(predict(describe(patch),load()))[0]
    width,height=image.size
    px=(np.arange(width,dtype=np.float32)-(x+w*.5))/max(w*.5,1)
    py=(np.arange(height,dtype=np.float32)-(y+h*.5))/max(h*.5,1)
    xx,yy=np.meshgrid(np.clip(px,-1.1,1.1),np.clip(py,-1.1,1.1))
    image_rgb=np.asarray(image,dtype=np.float32)[None]/255
    output=correct_patch(image_rgb,params[None],xx,yy)[0]
    return Image.fromarray(np.uint8(np.rint(output*255))),params
