import unittest
from pathlib import Path
import hard_panel as h


class Tests(unittest.TestCase):
    def setUp(self):
        self.run = dict(id=h.RUN,head_sha=h.SHA,status="completed",run_number=26,run_attempt=1,
                        conclusion="success",event="push",head_branch="devrun-panel")
        self.tasks = Path(__file__).with_name("tasks-panel.txt").read_text().split()
        self.jobs = [dict(name=n,run_attempt=1,run_id=h.RUN,status="completed",conclusion="success")
                     for n in ["plan"]+[f"run ({t})" for t in self.tasks]]

    def test_gate(self):
        self.assertEqual(len(h.validate(self.run,self.jobs)),29)
        for edit in [dict(status="in_progress"),dict(run_attempt=2),dict(head_sha="other"),dict(conclusion="cancelled")]:
            self.assertRaises(SystemExit,h.validate,self.run|edit,self.jobs)
        self.assertRaises(SystemExit,h.validate,self.run,self.jobs[:-1])
        self.jobs[1]["conclusion"]="failure"
        self.assertEqual(len(h.validate(self.run,self.jobs)),28)

    def test_end_to_end(self):
        from unittest.mock import patch
        import base64, contextlib, io, tempfile, json
        def fixture(path):
            if path.endswith(str(h.RUN)):
                return self.run
            if "/jobs?" in path:
                return {"jobs":self.jobs}
            assert path.startswith("contents/status.txt?ref=devrun-panel-out%2F52358243543%2F1%2F")
            assert path.endswith("-ARM-FULL29")
            return {"content":base64.b64encode(b"run rc=0 min=2 reward=0.0 429s=0\nEND done, encrypted 1M\n")}
        with tempfile.TemporaryDirectory() as folder:
            summary = Path(folder)/"summary"
            with patch.object(h,"get",side_effect=fixture), patch.dict(h.os.environ,
                    NVIDIA_KEYS="a b c d",GITHUB_STEP_SUMMARY=str(summary)), contextlib.redirect_stdout(io.StringIO()) as f:
                h.main()
            jobs=json.loads(f.getvalue())["include"]
            self.assertEqual([row["slot"] for row in jobs],[0,1,2,3]*2)
            self.assertEqual(len(set(row["task"] for row in jobs)),8)
            self.assertTrue(all(row["task"].endswith("@HARD8") for row in jobs))
            self.assertEqual(summary.read_text().count("0.0000%"),8)

    def test_missing(self):
        status="run rc=0 min=3 reward=0 429s=12 disk-left=1G\nEND done, encrypted 2M\n"
        self.assertEqual(h.reward(status),0.)
        for bad in [status+status,status.replace("rc=0","rc=1"),status.splitlines()[0],
                    status.replace("reward=0","reward=nan"),status.replace("reward=0","reward=None")]:
            self.assertRaises((ValueError,SystemExit),h.reward,bad)

    def test_selection(self):
        scores={t:i/30 for i,t in enumerate(h.validate(self.run,self.jobs))}
        batch=h.select(scores)
        self.assertEqual(len({t for _,_,t in batch}),8)
        for domain,group in h.DOMAINS.items():
            self.assertEqual([v for d,v,_ in batch if d==domain],sorted(scores[t] for t in group)[:2])
        self.assertRaises(SystemExit,h.select,{})


if __name__=="__main__":
    unittest.main()
