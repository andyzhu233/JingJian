"""Fit the studio lighting MLP on locally generated paired patches."""
import argparse
import json
import time
from pathlib import Path
import numpy as np
from PIL import Image

from studio_relight import SIDE, X, Y, OVAL, WEIGHTS, correct_patch, describe, limit_correction, predict

def examples(count, seed, references=None):
    rng=np.random.default_rng(seed)
    shape=(count,1,1)
    gl=rng.uniform(.29,.70,shape).astype(np.float32)
    warmth=rng.uniform(.055,.19,shape).astype(np.float32)
    blue=rng.uniform(.035,.14,shape).astype(np.float32)
    base=np.stack((gl+warmth,gl,np.maximum(.10,gl-blue)),axis=-1)
    center_shadow=-.075*(X**2+.4*Y**2)
    natural=(rng.normal(0,.031,shape)*X+rng.normal(0,.032,shape)*Y).astype(np.float32)
    texture=rng.normal(0,.014,(count,SIDE,SIDE)).astype(np.float32)
    clean=np.clip(base*np.exp((center_shadow+natural+texture)[...,None]),.05,.97).astype(np.float32)
    if references is not None:
        clean=references[rng.integers(0,len(references),size=count)]

    targets=rng.uniform([-.57,-.22,-.24,-.39,-.32],[.40,.22,.24,.39,.32],size=(count,5)).astype(np.float32)
    e,r,b,gx,gy=targets.T
    log_gain=e[:,None,None]+gx[:,None,None]*X+gy[:,None,None]*Y
    tint=np.stack((r,np.zeros_like(r),b),axis=1)
    gain=np.exp(log_gain[...,None]+tint[:,None,None,:])
    noise=rng.normal(0,.006,clean.shape).astype(np.float32)
    observed=np.clip(clean*gain+noise,0,1).astype(np.float32)
    return describe(observed),targets,clean,observed

def reference_patches(directory, rng):
    from imaging import load_photo
    paths=sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in {".jpg",".jpeg",".png"})
    if len(paths)<5:
        raise ValueError("请放入至少 5 张获授权的标准光照单人照。")
    rng.shuffle(paths)
    patches=[]
    for path in paths:
        try:
            photo,(x,y,w,h)=load_photo(path.read_bytes())
        except (OSError,ValueError) as exc:
            raise ValueError(f"训练参考照 {path.name} 无法预处理：{exc}") from exc
        patch=photo.crop((x,y,x+w,y+h)).resize((SIDE,SIDE),Image.Resampling.LANCZOS)
        patches.append(np.asarray(patch,dtype=np.float32)/255)
    holdout=max(2,len(patches)//5)
    return np.stack(patches[:-holdout]),np.stack(patches[-holdout:])

def train(steps, seed, references=None, warm_start=None, output=WEIGHTS):
    start=time.perf_counter()
    train_x,y,_,_=examples(4200,seed)
    val,truth,clean,observed=examples(800,seed+1)
    rng=np.random.default_rng(seed+2)
    reference_count=0
    if references is not None:
        real_train,real_val=reference_patches(references,rng)
        ref_x,ref_y,_,_=examples(2200,seed+3,real_train)
        train_x=np.concatenate((train_x,ref_x))
        y=np.concatenate((y,ref_y))
        val,truth,clean,observed=examples(800,seed+4,real_val)
        reference_count=len(real_train)+len(real_val)
    scale=np.maximum(train_x.std(axis=0),.006)
    mean=train_x.mean(axis=0)
    hidden=48
    params={"w1":rng.normal(0,.16,(train_x.shape[1],hidden)).astype(np.float32),
            "b1":np.zeros(hidden,np.float32),
            "w2":rng.normal(0,.05,(hidden,5)).astype(np.float32),
            "b2":np.zeros(5,np.float32)}
    if warm_start is not None:
        with np.load(warm_start,allow_pickle=False) as previous:
            mean=previous["mean"].copy()
            scale=previous["scale"].copy()
            for k,v in params.items():
                if previous[k].shape != v.shape:
                    raise ValueError("已有调光权重的形状与训练脚本不兼容。")
                params[k]=previous[k].copy()
    features=(train_x-mean)/scale
    adam={k:(np.zeros_like(v),np.zeros_like(v)) for k,v in params.items()}
    losses=[]
    for n in range(1,steps+1):
        indices=rng.integers(0,len(features),size=96)
        x=features[indices]
        activations=np.tanh(x@params["w1"]+params["b1"])
        error=activations@params["w2"]+params["b2"]-y[indices]
        slope=2*error/error.size
        before=slope@params["w2"].T*(1-activations**2)
        grads={"w1":x.T@before,"b1":before.sum(axis=0),
               "w2":activations.T@slope,"b2":slope.sum(axis=0)}
        for name,grad in grads.items():
            m,v=adam[name]
            m[:]=.9*m+.1*grad
            v[:]=.999*v+.001*(grad**2)
            params[name]-=.0025*(m/(1-.9**n))/(np.sqrt(v/(1-.999**n))+1e-7)
        losses.append(float(np.mean(error**2)))
        if n==1 or n%100==0 or n==steps:
            print(f"step {n}/{steps}, train loss: {np.mean(losses[-50:]):.6f}",flush=True)
    n_params=sum(v.size for v in params.values())
    params.update(mean=mean,scale=scale)
    estimates=predict(val,params)
    corrected=correct_patch(observed,limit_correction(estimates))
    before_mae=np.abs(observed[:,OVAL]-clean[:,OVAL]).mean()
    after_mae=np.abs(corrected[:,OVAL]-clean[:,OVAL]).mean()
    if not np.isfinite(after_mae) or after_mae>=before_mae:
        raise RuntimeError("The trained model failed the synthetic holdout.")
    output.parent.mkdir(exist_ok=True,parents=True)
    candidate=output.with_suffix(".partial")
    with candidate.open("wb") as dest:
        np.savez_compressed(dest,**params)
    candidate.replace(output)
    metrics={"method":"MLP; one tanh hidden layer; supervised lighting-parameter regression; Adam",
       "train_count":len(train_x),"holdout_count":len(val),
       "reference_photo_count":reference_count,"warm_started":warm_start is not None,
       "data":"locally generated paired exposure, color cast, and directional light patches"
              if not reference_count else "synthetic and reference-derived pairs; held-out reference portraits split before lighting perturbations",
       "device":"CPU","steps":steps,"seed":seed,"trainable_parameters":n_params,
       "train_mse_first_50":float(np.mean(losses[:50])),"train_mse_last_50":float(np.mean(losses[-50:])),
       "holdout_coefficient_mse":float(np.mean((truth-estimates)**2)),
       "holdout_rgb_mae_before":float(before_mae),"holdout_rgb_mae_after":float(after_mae),
       "holdout_relative_mae_reduction_pct":float(100*(1-after_mae/before_mae)),
       "training_seconds":round(time.perf_counter()-start,2)}
    output.with_suffix(".json").write_text(json.dumps(metrics,indent=2,ensure_ascii=False),encoding="utf-8")
    print(json.dumps(metrics,indent=2,ensure_ascii=False),flush=True)

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--steps",type=int,default=600)
    ap.add_argument("--seed",type=int,default=24050327)
    ap.add_argument("--references",type=Path,help="directory of authorized frontal photos with desired lighting")
    ap.add_argument("--warm-start",type=Path,help="previous .npz weights")
    ap.add_argument("--output",type=Path,default=WEIGHTS)
    args=ap.parse_args()
    if args.steps<1:
        ap.error("--steps must be positive")
    train(args.steps,args.seed,args.references,args.warm_start,args.output)
