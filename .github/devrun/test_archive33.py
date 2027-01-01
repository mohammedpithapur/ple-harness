"""Synthetic logs only. Never use the real certificate or private task data."""
import io
import subprocess as sp
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parent

class Archive(unittest.TestCase):
    def test_metrics(self):
        with tempfile.TemporaryDirectory() as d:
            for value in ("none","None","","nan","-1","inf","abc","0","0.0","0.75"):
                run=sp.run([sys.executable,str(ROOT/"metrics.py"),d,value],capture_output=True,text=True,check=True)
                self.assertFalse(run.stderr)
                self.assertEqual("no measured reward" in run.stdout,value not in ("0","0.0","0.75"))

    def test_archives(self):
        with tempfile.TemporaryDirectory() as temp:
            d=Path(temp)
            sp.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-subj","/CN=synthetic",
                    "-keyout","key","-out","cert"],cwd=d,capture_output=True,check=True)
            for mode in ("setup","no_output","partial","complete","fallback","invalid_cert"):
                with self.subTest(mode=mode):
                    w=d/mode
                    (w/"logs").mkdir(parents=True)
                    (w/"logs/run.log").write_text("PRIVATE_STARTUP_DETAIL")
                    (w/"local.env").write_text("PRIVATE_ENV")
                    if mode in ("partial","complete","fallback"):
                        (w/"out").mkdir()
                        (w/"out/test").write_text("partial")
                    run=sp.run(["bash","-c", """
set -uo pipefail
W=$PWD; L=$W/logs; CERT=$W/../cert; phase=$1
say(){ echo "$*" >> "$W/status.txt"; }
publish(){ echo "$1" >> "$W/calls"; }
cleanup_queue(){ rm -f "$W/local.env"; }
source "$2/archive33.sh"
if [[ $phase == invalid_cert ]]; then CERT=missing; fi
tar(){ if [[ "$phase" == fallback && " $* " == *" out "* ]]; then return 1; fi; command tar "$@"; }
trap 'finish_run "$?"' EXIT
[[ $phase == complete ]]
""","test",mode,str(ROOT)],cwd=w,capture_output=True)
                    self.assertEqual(run.returncode,0 if mode=="complete" else 1)
                    self.assertEqual(len((w/"calls").read_text().splitlines()),1)
                    status=(w/"status.txt").read_text()
                    self.assertNotIn("PRIVATE",status)
                    self.assertFalse((w/"local.env").exists())
                    chunks=sorted((w/"up").glob("out.cms.*"))
                    if mode=="invalid_cert":
                        self.assertFalse(chunks)
                        self.assertIn("export failed",status)
                        continue
                    encrypted=b"".join(x.read_bytes() for x in chunks)
                    plain=sp.run(["openssl","cms","-decrypt","-inform","DER","-binary","-inkey","key"],
                                 input=encrypted,cwd=d,capture_output=True,check=True).stdout
                    with tarfile.open(fileobj=io.BytesIO(plain)) as archive:
                        self.assertEqual(archive.extractfile("logs/run.log").read(),b"PRIVATE_STARTUP_DETAIL")
                        self.assertNotIn("local.env",archive.getnames())
                        self.assertEqual("out/test" in archive.getnames(),mode in ("partial","complete"))

if __name__=="__main__":
    unittest.main()
