import glob,os
from PIL import Image
for what in ('1-rest','2-speaking','3-other-theme'):
    for theme in ('light','dark'):
        ims=[Image.open(glob.glob('pictures/*-%s-%d-%s.png'%(theme,w,what))[0]).convert('RGB') for w in (1440,1100,1024,390)]
        s=Image.new('RGB',(sum(i.width for i in ims)+60,max(i.height for i in ims)),'white'); x=0
        for i in ims: s.paste(i,(x,0)); x+=i.width+20
        s.save('pictures/sheet-%s-%s.png'%(theme,what))
