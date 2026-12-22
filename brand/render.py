"""Draws the Deload logo: one weight plate, half in the dark.

Needs numpy and Pillow. Run: python3 brand/render.py"""
import os
import numpy as np
from PIL import Image, ImageDraw
HERE=os.path.dirname(os.path.abspath(__file__))
def blur(m,s):
    p=int(s*3)+2; m=np.pad(m,p,mode="edge"); h,w=m.shape
    k=np.exp(-2*(np.pi*s)**2*(np.fft.fftfreq(h)[:,None]**2+np.fft.rfftfreq(w)[None]**2))
    return np.fft.irfft2(np.fft.rfft2(m)*k,s=(h,w))[p:-p,p:-p]
W,H=1600,900
Y,X=np.mgrid[0:H,0:W].astype('f4')
def ss(a,b,x): t=np.clip((x-a)/(b-a),0,1); return t*t*(3-2*t)
def plate(img,cx,cy,R,squash,rot,thick,light,near,far,top):
    """A solid plate. Light falls along `light` degrees; focus goes from `near` to `far` blur."""
    a=np.radians(rot); u=(X-cx)*np.cos(a)+(Y-cy)*np.sin(a); v=-(X-cx)*np.sin(a)+(Y-cy)*np.cos(a)
    q=lambda du,r: np.hypot((u-du)/squash,v)-r
    body=np.min([q(d,R) for d in np.linspace(0,thick,14)],0)
    mask=ss(1,-1,body); face=ss(1.5,-1.5,q(0,R)); hole=ss(1.5,-1.5,q(0,R*.15)); wall=ss(1.5,-1.5,np.maximum(q(0,R*.15),-q(thick*.8,R*.15)))
    b=np.radians(light); g=((X-cx)*np.cos(b)+(Y-cy)*np.sin(b))/R
    lit=.03+.97*ss(-1.0,1.05,g)
    tone=top*lit*(.62+.38*face); rim=ss(6,0,np.abs(q(0,R)))*face; tone=tone+rim*top*.16*lit
    dish=ss(R*.05,0,np.abs(q(0,R*.74))); tone=tone*(1-.16*dish*face)
    alpha=mask*(1-hole*(1-wall)); tone=tone*(1-.80*wall)
    f=ss(-1,1,g)
    def soft(m,s): return blur(m,s)
    A=soft(alpha*tone,near)*f+soft(alpha*tone,far)*(1-f); M=soft(alpha,near)*f+soft(alpha,far)*(1-f)
    return img*(1-M*.92)+A
def finish(img,name):
    rng=np.random.default_rng(4); n=blur(rng.normal(0,1,img.shape),.55); n/=n.std()
    out=img+n*(.006+.045*np.sqrt(np.clip(img,0,1))*.55)
    Image.fromarray((255*np.clip(out,0,1)).round().astype('uint8')).save(f'{HERE}/{name}',optimize=True)
bg=np.full((H,W),.022,'f4')
a=plate(bg,800,450,330,.72,16,46,140,1.6,26,.50); finish(a,'homage/one-plate.png')
b=plate(bg,1330,190,330,.60,28,50,50,14,34,.40)
b=plate(b,170,300,300,.52,-20,44,200,16,34,.34)
b=plate(b,760,520,265,.74,16,40,140,1.4,18,.54); finish(b,'homage/three-plates.png')

# The same plate, larger, for the logo.
W=H=1024; Y,X=np.mgrid[0:H,0:W].astype('f4')
finish(plate(np.full((H,W),.022,'f4'),495,510,420,.72,16,58,140,2,33,.50),'icon.png')
mask=Image.new('L',(4096,4096)); ImageDraw.Draw(mask).rounded_rectangle((0,0,4095,4095),192*4,fill=255)  # 24 px at 128 wide.
icon=Image.open(f'{HERE}/icon.png').convert('LA'); icon.putalpha(mask.resize((W,H),Image.LANCZOS)); icon.save(f'{HERE}/icon.png',optimize=True)
Image.open(f'{HERE}/homage/one-plate.png').crop((0,50,1600,850)).resize((1280,640),Image.LANCZOS).save(f'{HERE}/social.png',optimize=True)
