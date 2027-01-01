"""Local resource checks before starting an observer."""
import ctypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

budget=33554432

def cmd(*args,limit=25):
    return subprocess.run(args,check=True,text=True,capture_output=True,timeout=limit).stdout.strip()

def admission():
    if sys.platform.startswith('linux'):
        def sample():
            return list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
        a=sample();time.sleep(1);delta=[b-x for x,b in zip(a,sample())]
        idle=delta[3]/sum(delta)
        ram=int(re.search(r'MemAvailable:\s+(\d+)',Path('/proc/meminfo').read_text())[1])*1024
        return idle>=.10 and ram>=4*1024**3 and space_available()
    if sys.platform!='darwin':raise RuntimeError('no resource adapter for this host')
    lib=ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    def ticks():
        v=(ctypes.c_uint*4)()
        if lib.host_statistics(lib.mach_host_self(),3,v,ctypes.byref(ctypes.c_uint(4))): raise RuntimeError('no CPU sample')
        return list(v)
    a=ticks();time.sleep(1);d=[b-c for b,c in zip(ticks(),a)]
    idle=d[2]/sum(d)
    vm=cmd('vm_stat')
    ram=int(re.search(r'page size of (\d+)',vm)[1])*sum(int(x) for x in re.findall(r'Pages (?:free|inactive|purgeable|speculative):\s*(\d+)',vm))
    pressure=int(cmd('sysctl','-n','kern.memorystatus_vm_pressure_level'))
    return idle>=.10 and ram>=4*1024**3 and pressure<4 and space_available()

def space_available():
    scratch=Path(cmd('diskm','volume','path','scratch',limit=90)).resolve()
    if not os.path.ismount(scratch) or shutil.disk_usage(scratch).free<budget:raise RuntimeError('scratch unavailable')
    return True
