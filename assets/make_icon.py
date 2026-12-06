from PIL import Image, ImageDraw
import math
INK=(16,28,36,255); LCD=(226,236,238,255); BEZ=(22,27,34,255); EDGE=(48,54,61,255); KEY=(31,41,55,255); KEYB=(70,86,104,255); GLOW=(88,166,255,255)
# glifos de LCD propios (rejilla 8x12, trazo de 2)
G={
"S":[".#######","##.....#","#.......","#.......","##......",".######.","......##",".......#","#.....##","#######."],
"5":["########","########","##......","##......","#######.","########","......##","......##","########","#######."],
"0":[".######.","########","##....##","##....##","##....##","##....##","##....##","##....##","########",".######."],
}
def lcd_art(gw, gh, detail):
    """pixeles del LCD (rejilla gw x gh)"""
    im=Image.new("1",(gw,gh),0); d=ImageDraw.Draw(im)
    word="S5000" if gw>=40 else "S5"
    cw=8; sp=2 if detail else 1
    tw=len(word)*cw+(len(word)-1)*sp
    x0=(gw-tw)//2; y0=6 if detail else max(1,(gh-10)//2-3)
    for i,ch in enumerate(word):
        for r,row in enumerate(G[ch]):
            for c,v in enumerate(row):
                if v=="#": im.putpixel((x0+i*(cw+sp)+c,y0+r),1)
    if detail:
        d.line([(2,y0+13),(gw-3,y0+13)],fill=1)
        # forma de onda
        cy=y0+23; amp=7
        pts=[(x, cy-round(amp*math.sin((x-3)*0.55)*math.exp(-(x-3)/(gw*0.38)))) for x in range(3,gw-3)]
        for a,b in zip(pts,pts[1:]):
            d.line([a,b],fill=1); d.line([(a[0],a[1]+1),(b[0],b[1]+1)],fill=1)
        # teclas en pantalla
        by=gh-8
        d.rectangle([2,by,gw//2-3,gh-3],outline=1); d.rectangle([gw//2+2,by,gw-3,gh-3],fill=1)
    else:
        d.line([(1,y0+12),(gw-2,y0+12)],fill=1)
    return im
def icon(size):
    S=1024; im=Image.new("RGBA",(S,S),(0,0,0,0)); d=ImageDraw.Draw(im)
    big=size>=64
    pad=24 if big else 0
    d.rounded_rectangle([pad,pad+40 if big else pad,S-pad-1,S-pad-41 if big else S-pad-1],radius=150 if big else 120,fill=BEZ,outline=EDGE,width=14)
    if big:   # teclas F a los lados
        for i in range(4):
            y=250+i*150
            for x in (70,S-70-96):
                d.rounded_rectangle([x,y,x+96,y+70],radius=16,fill=KEY,outline=KEYB,width=6)
        lx0,lx1,ly0,ly1=200,S-200,150,S-150
    else:
        lx0,lx1,ly0,ly1=110,S-110,170,S-170
    d.rounded_rectangle([lx0-14,ly0-14,lx1+14,ly1+14],radius=30,fill=(10,14,18,255))
    d.rectangle([lx0,ly0,lx1,ly1],fill=LCD)
    gw,gh=(56,44) if size>=128 else (54,42) if big else (48,26) if size>=32 else (20,14)
    art=lcd_art(gw,gh,detail=size>=64)
    cell=min((lx1-lx0)/gw,(ly1-ly0)/gh)
    ox=lx0+((lx1-lx0)-gw*cell)/2; oy=ly0+((ly1-ly0)-gh*cell)/2
    g=0.12 if size>=128 else 0.0
    for y in range(gh):
        for x in range(gw):
            if art.getpixel((x,y)):
                d.rectangle([ox+x*cell+cell*g,oy+y*cell+cell*g,ox+(x+1)*cell-cell*g-1,oy+(y+1)*cell-cell*g-1],fill=INK)
    if big:   # piloto azul
        d.ellipse([S//2-22,S-128,S//2+22,S-84],fill=GLOW)
    return im.resize((size,size),Image.LANCZOS)
sizes=[16,24,32,48,64,128,256]
imgs={s:icon(s) for s in sizes}
imgs[256].save("s5000_icon.png")
imgs[256].save("s5000_icon.ico",sizes=[(s,s) for s in sizes],append_images=[imgs[s] for s in sizes[:-1]])
prev=Image.new("RGBA",(700,300),(40,44,52,255)); x=10
for s in [256,128,64,48,32,24,16]:
    prev.paste(imgs[s],(x,20),imgs[s]); x+=s+14
prev2=Image.new("RGBA",(700,300),(240,240,240,255)); x=10
for s in [256,128,64,48,32,24,16]:
    prev2.paste(imgs[s],(x,20),imgs[s]); x+=s+14
out=Image.new("RGBA",(700,600)); out.paste(prev,(0,0)); out.paste(prev2,(0,300)); out.save("preview.png")

import base64,io
for n in (64,32):
    b=io.BytesIO(); imgs[n].save(b,"PNG"); open(f"b64_{n}.txt","w").write(base64.b64encode(b.getvalue()).decode())
