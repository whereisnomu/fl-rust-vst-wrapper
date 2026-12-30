import unittest
from unittest.mock import patch
import plugin_matrix as m


class Matrix(unittest.TestCase):
    def setUp(self):
        self.log="load_ms=50 status=Running first_signal_wall_ms=123.4 peak=0.25 final_status=Stopped"
        self.ready="inner_ready_ms=100 "

    def test_requires_inner_worker(self):
        self.assertEqual(m.classify(0,self.log,"",True)["status"],"incomplete")
        self.assertEqual(m.classify(0,self.ready+self.log,"load_ready pid=9",True)["status"],"signal")

    def test_worker_failure_overrides_audio(self):
        result=m.classify(0,self.ready+self.log,"load_ready pid=9 worker_failed",True)
        self.assertEqual(result["status"],"error")

    def test_silence_is_not_crash(self):
        result=m.classify(0,self.log.replace("123.4","-1.000"),"",False)
        self.assertEqual(result["status"],"silent")

    def test_exit_failure(self):
        self.assertEqual(m.classify(1,self.log,"",False)["status"],"error")

    def test_route_difference(self):
        with patch.object(m,"run",side_effect=[{"status":"signal"},{"status":"timeout"}]):
            node=m.check({"name":"example"},1)
            self.assertEqual(node.get("outcome"),"rust_review")
