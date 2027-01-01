"""Per-user Windows DPAPI storage. Never log the contents of a keypair."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
from solders.keypair import Keypair

class Blob(c.Structure):
    _fields_=[('size',w.DWORD),('data',c.c_void_p)]

def protect(raw,decrypt=False):
    crypt=c.WinDLL('crypt32',use_last_error=True)
    kernel=c.WinDLL('kernel32',use_last_error=True)
    fn=crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes=[c.POINTER(Blob),c.c_void_p,c.c_void_p,c.c_void_p,c.c_void_p,w.DWORD,c.POINTER(Blob)]
    fn.restype=w.BOOL
    kernel.LocalFree.argtypes=[c.c_void_p]
    kernel.LocalFree.restype=c.c_void_p
    buf=c.create_string_buffer(raw)
    source=Blob(len(raw),c.addressof(buf))
    dest=Blob()
    try:
        if not fn(c.byref(source),None,None,None,None,1,c.byref(dest)):
            raise ValueError('Windows could not unlock the local fee wallet under this account.')
        return c.string_at(dest.data,dest.size)
    finally:
        c.memset(c.addressof(buf),0,c.sizeof(buf))
        if dest.data:
            c.memset(dest.data,0,dest.size)
            kernel.LocalFree(dest.data)

def read_local(path):
    return Keypair.from_bytes(protect(Path(path).read_bytes(),True))

