"""Run project tests with outbound connections and non-Python executables blocked."""
from pathlib import Path
import subprocess
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]


def offline(event,args):
    if event=="subprocess.Popen":
        # On Windows executable may be None and argv a single quoted command line.
        command=args[1]
        if isinstance(command,str):
            python=command.startswith(subprocess.list2cmdline([sys.executable])+" ")
        else:
            python=command[0]==sys.executable
        if not python or args[0] not in (None,sys.executable):
            raise PermissionError("External CLI blocked in offline tests")
    if event=="socket.connect" and args[1][0] not in ("localhost","127.0.0.1","::1"):
        raise RuntimeError("External network blocked in offline tests")


if __name__=="__main__":
    sys.addaudithook(offline)
    sys.path[:0]=[str(ROOT),str(ROOT/"tests")]
    suite=unittest.defaultTestLoader.discover(str(ROOT/"tests"))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromName("verify_invariants"))
    sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
