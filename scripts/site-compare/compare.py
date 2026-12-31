import glob,os,sys
from PIL import Image,ImageChops
def differ(f,to):
    a,b=[Image.open(x).convert('RGB') for x in (f,f.replace('-before','-'+to))]
    if a.size!=b.size: return 'size'
    d=ImageChops.difference(a,b); return d.getbbox() and (d.getbbox(),'by up to',max(m for _,m in d.getextrema()))
files=sorted(glob.glob('pictures/*-before.png')); bad=0
for f in files:
    after,again=differ(f,'after'),differ(f,'again'); bad+=bool(after)
    print(os.path.basename(f)[:-11],Image.open(f).size,'DIFFERS %s'%(after,) if after else 'identical','| before twice:','DIFFERS %s'%(again,) if again else 'identical')
print(len(files),'pairs,',bad,'different'); sys.exit(bool(bad) or not files)
