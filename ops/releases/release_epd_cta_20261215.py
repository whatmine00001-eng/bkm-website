"""One-time, single-file editorial correction for 24bkm.com."""
import datetime, fcntl, hashlib, os, stat, sys, tempfile
from pathlib import Path
NAME='news-epd-2026.html'
BEFORE='1c9bbe0051c60d0b35c9bd3dca431d16e18ccdf41e19539f455e90822fa8b4db'
AFTER='3ff10fc4bc4bd129a9fca3c0928322eda0bda1c5cf887404522949f555daacce'
OLD=' На этапе тестирования заявку можно отправить по электронной почте.'.encode()
def sha(b): return hashlib.sha256(b).hexdigest()
def read(p):
    with os.fdopen(os.open(p, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.getuid() or s.st_nlink!=1 or s.st_size>120000:
            raise RuntimeError('Unexpected file identity')
        return f.read(), stat.S_IMODE(s.st_mode)
def staged(p,b,mode):
    with p.open('xb') as f:
        f.write(b); f.flush(); os.fchmod(f.fileno(),mode); os.fsync(f.fileno())
def run(root,private,apply):
    if root.resolve()!=root.absolute() or not root.is_dir() or private.resolve()!=private.absolute() or root==private or root in private.parents:
        raise RuntimeError('Incorrect release paths')
    private.mkdir(mode=0o700,exist_ok=True)
    s=private.stat()
    if s.st_uid!=os.getuid() or s.st_mode&0o077 or s.st_dev!=root.stat().st_dev:
        raise RuntimeError('Unexpected private backup location')
    lock=os.open(private/'lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        p=root/NAME
        b,mode=read(p)
        if sha(b)==AFTER: return 'Already published'
        if sha(b)!=BEFORE or b.count(OLD)!=1: raise RuntimeError('Live changed; no write')
        new=b.replace(OLD,b'',1)
        if sha(new)!=AFTER: raise RuntimeError('Unexpected patch')
        if not apply: return 'Dry run passed'
        d=Path(tempfile.mkdtemp(prefix='epd-cta-20261215-',dir=private))
        staged(d/'original',b,mode); staged(d/'candidate',new,mode)
        if read(d/'original')[0]!=b or read(d/'candidate')[0]!=new or read(p)!=(b,mode): raise RuntimeError('Concurrent update or staging mismatch')
        os.replace(d/'candidate',p)
        try:
            if read(p)!=(new,mode): raise RuntimeError('Publication check failed')
        except BaseException:
            if read(p)[0]==new:
                staged(d/'rollback',b,mode)
                os.replace(d/'rollback',p)
            raise
        return 'Published one exact correction; original backed up'
    finally:
        os.close(lock)
if __name__=='__main__':
    host=Path.home()
    if host.name!='cn705088' or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).date().isoformat()!='2026-12-15' or sys.argv[1:] not in ([],['--apply']):
        raise SystemExit('Unexpected account, date or arguments')
    print(run(host/'public_html',host/'.bkm_news_publish','--apply' in sys.argv))
