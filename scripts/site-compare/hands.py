import glob,os,sys
from PIL import Image,ImageChops
bad=0
for f in sorted(glob.glob('pictures/hand-*-meant.png')):
    row=[]
    for to in ('again','fixed','today'):
        a,b=[Image.open(x).convert('RGB') for x in (f,f.replace('-meant','-'+to))]; d=ImageChops.difference(a,b); box=d.getbbox()
        row.append(to+': '+('identical' if not box else 'DIFFERS %s by up to %d'%(box,max(m for _,m in d.getextrema())))); bad+=to=='fixed' and bool(box)
    print(os.path.basename(f)[:-10],' | '.join(row))
print('pictures of the fixed page that differ:',bad); sys.exit(bool(bad))
