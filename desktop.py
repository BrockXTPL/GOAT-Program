"""The Burning Goat for Windows. Command line switches can only run offline checks."""
import ctypes as ct
from ctypes import wintypes as win
from pathlib import Path
import sys,io,unittest,time,tempfile
from hashlib import sha256

APP_ID='BurningGoat.PrivateLauncher.Desktop'
ROOT=Path(__file__).resolve().parent

def rehearse():
    from test_rehearsal import Rehearsal
    from test_watch import WatchTests,CheckpointTests
    from test_funding import Funding
    suite=unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls) for cls in (Rehearsal,WatchTests,CheckpointTests,Funding))
    result=unittest.TextTestRunner(stream=io.StringIO()).run(suite)
    return 0 if result.wasSuccessful() and result.testsRun==30 and not result.skipped else 7

def claim_instance():
    kernel=ct.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.argtypes=[ct.c_void_p,win.BOOL,win.LPCWSTR]
    kernel.CreateMutexW.restype=win.HANDLE
    ct.set_last_error(0)
    mutex=kernel.CreateMutexW(None,False,'Local\\'+APP_ID)
    err=ct.get_last_error()
    if not mutex:
        raise ct.WinError(err)
    if err==183:
        user=ct.WinDLL('user32',use_last_error=True)
        user.FindWindowW.argtypes=[win.LPCWSTR,win.LPCWSTR]
        user.FindWindowW.restype=win.HWND
        user.ShowWindow.argtypes=[win.HWND,ct.c_int]
        user.SetForegroundWindow.argtypes=[win.HWND]
        for _ in range(25):
            hwnd=user.FindWindowW('TkTopLevel','The Burning Goat')
            if hwnd:
                user.ShowWindow(hwnd,9)
                user.SetForegroundWindow(hwnd)
                break
            time.sleep(.08)
        return False
    return True  # OS closes the mutex when this process exits.

def main():
    args=sys.argv[1:]
    if args==['--rehearse']:return rehearse()
    if args==['--check-local-keeper']:
        from launcher import USER,load_settings
        from keeper import signing_key,K
        cfg=load_settings(USER)
        signing_key(Path(cfg['fee_key']),K(cfg['keeper']))
        return 0
    testing=args==['--smoke-test']
    if args and not testing:return 2
    identity=ct.windll.shell32.SetCurrentProcessExplicitAppUserModelID
    identity.argtypes=[win.LPCWSTR];identity.restype=ct.c_long
    if identity(APP_ID)!=0:return 3
    if not testing and not claim_instance():return 0
    import launcher
    if not testing:
        launcher.main()
        return 0
    from keeper import RELEASE
    if sha256((ROOT/'goat.so').read_bytes()).hexdigest()!=RELEASE:return 4
    if not all((ROOT/p).is_file() for p in ('goat-test-only.so','dashboard/public/goat.png','dashboard/api/status.py','dashboard/markets.py','dashboard/policy.py')):return 5
    with tempfile.TemporaryDirectory() as d:
        root=launcher.Tk()
        root.withdraw()
        app=launcher.Window(root,Path(d))
        try:
            if app.mode!='idle' or app.elapsed.get()!='DISARMED' or app.box.cget('state')!='disabled':return 6
            app.demo.invoke()
            until=time.monotonic()+70
            while app.mode!='idle' and time.monotonic()<until:
                root.update()
                time.sleep(.025)
            if not app.status.get().startswith('Rehearsal passed'):return 8
            if app.mode!='idle' or app.policy is not None or app.settings:return 9
            if list(Path(d).iterdir()):return 10
            return 0
        finally:
            app.close()

if __name__=='__main__':
    try:result=main()
    except Exception:
        if len(sys.argv)==1:raise
        result=11
    raise SystemExit(result)
