import glob,os,sys
from PIL import Image,ImageChops
bad=0; files=sorted(glob.glob('pictures/*-before.png'))
for f in files:
    a,b=[Image.open(x).convert('RGB') for x in (f,f.replace('-before','-after'))]
    d=ImageChops.difference(a,b) if a.size==b.size else None; box=d.getbbox() if d else 'size'
    bad+=bool(box); print(os.path.basename(f)[:-11],a.size,'identical' if not box else ('DIFFERS',box,d and max(m for _,m in d.getextrema())))
print(len(files),'pairs,',bad,'different'); sys.exit(bool(bad) or not files)
