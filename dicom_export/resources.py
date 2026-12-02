import ctypes
import os
import shutil
import time
from pathlib import Path


class _MemoryStatus(ctypes.Structure):
    _fields_=[("length",ctypes.c_ulong),("memory_load",ctypes.c_ulong),("total_physical",ctypes.c_ulonglong),("available_physical",ctypes.c_ulonglong),("total_page_file",ctypes.c_ulonglong),("available_page_file",ctypes.c_ulonglong),("total_virtual",ctypes.c_ulonglong),("available_virtual",ctypes.c_ulonglong),("available_extended_virtual",ctypes.c_ulonglong)]


def cpu_percent():
    """Return a fresh system CPU sample using the same method as BVO Import."""
    if os.name=="nt":
        def sample():
            idle=ctypes.c_ulonglong();kernel=ctypes.c_ulonglong();user=ctypes.c_ulonglong()
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle),ctypes.byref(kernel),ctypes.byref(user)):return None
            return idle.value,kernel.value+user.value
        first=sample();time.sleep(.1);second=sample()
        if not first or not second or second[1]<=first[1]:return None
        idle_delta=second[0]-first[0];total_delta=second[1]-first[1]
        if idle_delta<0 or idle_delta>total_delta:return None
        return max(0,min(100,100*(1-idle_delta/total_delta)))
    try:return min(100,100*os.getloadavg()[0]/max(1,os.cpu_count() or 1))
    except OSError:return None


def available_memory_gb():
    if os.name=="nt":
        memory=_MemoryStatus();memory.length=ctypes.sizeof(memory)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):return None
        return memory.available_physical/(1024**3)
    try:
        values={}
        with open("/proc/meminfo",encoding="ascii") as stream:
            for line in stream:
                key,value=line.split(":",1);values[key]=int(value.strip().split()[0])
        return values.get("MemAvailable",0)/(1024**2)
    except (OSError,ValueError):return None


def snapshot(data_dir):
    try:free_disk_gb=shutil.disk_usage(Path(data_dir)).free/(1024**3)
    except OSError:free_disk_gb=None
    return {"cpu_percent":cpu_percent(),"available_memory_gb":available_memory_gb(),"free_disk_gb":free_disk_gb}


class CapacityGuard:
    """Cooperative load guard. Windows process priority supplies the hard preference."""
    def __init__(self,settings,stop_event=None):
        self.max_cpu=float(settings.get("max_cpu_percent",50));self.min_memory_gb=float(settings.get("min_available_memory_gb",2));self.delay=max(0,int(settings.get("inter_file_delay_ms",5)))/1000
        self.poll=max(1,int(settings.get("capacity_poll_seconds",1)));self.stop_event=stop_event
        self._sample_at=0.0
        self._sample_value=(None,None)

    def sample(self,force=False):
        """Return cached capacity data between configured polling intervals."""
        now=time.monotonic()
        if not force and now-self._sample_at < self.poll:
            return self._sample_value
        self._sample_value=(cpu_percent(),available_memory_gb())
        self._sample_at=now
        return self._sample_value

    def wait(self,cancel=None,status=None):
        waited=False
        while True:
            if cancel:cancel()
            cpu,memory=self.sample()
            cpu_high=cpu is not None and cpu>self.max_cpu
            memory_low=memory is not None and memory<self.min_memory_gb
            if not cpu_high and not memory_low:return waited
            waited=True
            if status:status(cpu,memory)
            if self.stop_event and self.stop_event.wait(self.poll):return waited
            time.sleep(0 if self.stop_event else self.poll)
            self.sample(force=True)

    def rest(self):
        if self.delay:
            if self.stop_event:self.stop_event.wait(self.delay)
            else:time.sleep(self.delay)


def lower_process_priority():
    if os.name!="nt":return False
    try:
        # BELOW_NORMAL_PRIORITY_CLASS: other server workloads win under contention.
        return bool(ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x00004000))
    except (AttributeError,OSError):return False
