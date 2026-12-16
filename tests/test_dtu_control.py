import struct
import unittest
from unittest.mock import patch
from dtu_control import DtuControl

class FakeSocket:
 def __init__(self,data):self.data=data;self.sent=b''
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def settimeout(self,n):pass
 def sendall(self,b):self.sent=b
 def recv(self,n):
  b=self.data[:min(n,2)];self.data=self.data[len(b):];return b

class DtuTests(unittest.TestCase):
 def frame(self,data,unit=1):return struct.pack('>HHHB',17,0,len(data)+1,unit)+data
 def test_fragmented_read(self):
  sock=FakeSocket(self.frame(bytes([3,4])+struct.pack('>HH',90,100)))
  with patch('socket.create_connection',return_value=sock):
   self.assertEqual(DtuControl('host').transaction(3,0xD007,2),[90,100])
 def test_only_temporary_limit_write(self):
  d=DtuControl('host')
  with patch.object(d,'transaction') as request:d.request_limit(90,{})
  request.assert_called_once_with(6,0xD001,90)
 def test_reject_bad_unit_and_exception_and_short_registers(self):
  for frame in [self.frame(bytes([3,2,0,100]),unit=2),self.frame(bytes([0x83,1])),self.frame(bytes([3,2,0,100]))]:
   with patch('socket.create_connection',return_value=FakeSocket(frame)):
    with self.assertRaises(ValueError):DtuControl('host').transaction(3,0xD007,2)
 def test_reject_bad_limits(self):
  for n in [True,1,101,20.5]:
   with self.assertRaises(ValueError):DtuControl('host').request_limit(n,{})
 def test_command_is_written_once_then_not_repeated(self):
  d=DtuControl('host')
  with patch.object(d,'transaction') as request:
   state=dict(state='online',port_limits_pct=[100]*4)
   d.request_limit(100,state);request.assert_called_once_with(6,0xD001,100)
   d.request_limit(100,state);request.assert_called_once_with(6,0xD001,100)

 def test_limit_request_sends_the_documented_modbus_frame(self):
  response=bytes([6])+struct.pack('>HH',0xD001,35)
  sock=FakeSocket(self.frame(response))
  with patch('socket.create_connection',return_value=sock):
   DtuControl('host').request_limit(35,{})
  self.assertEqual(sock.sent,struct.pack('>HHHBBHH',17,0,6,1,6,0xD001,35))

 def test_write_ack_does_not_confirm_application(self):
  d=DtuControl('host')
  ports=[x for _ in range(4) for x in (1,100,0,0,0,0)]
  with patch.object(d,'transaction',side_effect=[None,[1],ports,[0,1000],ValueError()]):
   d.request_limit(35,{})
   state=d.snapshot()
  self.assertEqual(state['last_command_pct'],35)
  self.assertFalse(state['last_command_confirmed'])

 def test_only_all_four_reported_limits_confirm_application(self):
  d=DtuControl('host');d.last_command=35
  for limits,confirmed in [([35]*4,True),([35,35,35,100],False)]:
   ports=[x for limit in limits for x in (1,limit,0,0,0,0)]
   with patch.object(d,'transaction',side_effect=[[1],ports,[0,1000],ValueError()]):
    self.assertEqual(d.snapshot()['last_command_confirmed'],confirmed)

 def test_failed_write_does_not_record_command(self):
  d=DtuControl('host')
  with patch.object(d,'transaction',side_effect=TimeoutError()):
   with self.assertRaises(TimeoutError):d.request_limit(35,{})
  self.assertIsNone(d.last_command)
 def test_snapshot_retries_a_transient_timeout(self):
  d=DtuControl('host')
  ports=[]
  for _ in range(4):ports += [1,17,0,0,0,0]
  # La télémétrie détaillée par entrée est facultative : son échec ne doit
  # pas annuler la lecture globale déjà validée.
  with patch.object(d,'transaction',side_effect=[TimeoutError(),[1],ports,[0,9223],ValueError()]):
   state=d.snapshot()
  self.assertEqual(state['state'],'online')
  self.assertEqual(state['power_w'],922.3)
  self.assertEqual(state['port_limits_pct'],[17]*4)
