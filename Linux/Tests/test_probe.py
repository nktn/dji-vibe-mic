"""合成データで dji_probe.py を確かめる。使い方: python3 test_probe.py <liblc3.so のパス>"""
import pathlib,sys,ctypes,math,random
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import dji_probe as p
LIB=sys.argv[1]
U=bytes.fromhex("5516050419000001 77E6000000050008000000000000".replace(" ",""))
D=bytes.fromhex("5516050719000001 7728000001050008000000000000".replace(" ",""))
L=ctypes.CDLL(LIB)
L.lc3_encoder_size.restype=ctypes.c_uint
m=ctypes.create_string_buffer(L.lc3_encoder_size(5000,48000)+16); a=(ctypes.addressof(m)+15)&~15
L.lc3_setup_encoder.restype=ctypes.c_void_p; L.lc3_setup_encoder.argtypes=[ctypes.c_int]*3+[ctypes.c_void_p]
h=L.lc3_setup_encoder(5000,48000,0,a); L.lc3_encode.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_void_p]
def voice(f):
    w=(ctypes.c_int16*240)(*[int(8000*math.sin(2*math.pi*1000*(f*240+i)/48000)) for i in range(240)])
    o=ctypes.create_string_buffer(111); assert L.lc3_encode(h,0,w,1,111,o)==0; return o.raw
bits="0001100001000"; st=b"".join(D if b=="1" else U for b in bits)
data=b""
for b in range(0,len(st),5):
    n=min(5,len(st)-b); data+=bytes([0xaa,n<<2,3])
    for k in range(b,b+n): data+=bytes([0]*6+[0x55,0,0,0,0x10,st[k],k&255])+voice(k)+b"\0"
    data+=bytes([0xaa,0x55,0xa5,0xa5])
for mode in ("whole","1byte","random"):
    ev=[];pcm=[];d=p.Decoder(LIB)
    r=p.Radio(ev.append,lambda v:pcm.extend(d.decode(v))); i=0
    while i<len(data):
        n={"whole":len(data),"1byte":1,"random":random.randint(1,900)}[mode]; r.feed(data[i:i+n]); i+=n
    assert ["01"[e] for e in ev]==list(bits),ev
    assert (r.frames,r.lost,r.bad,r.garbage)==(len(st),0,0,0)
    tail=pcm[4800:]; z=sum(1 for x,y in zip(tail,tail[1:]) if x<0<=y)/(len(tail)/48000)
    assert abs(z-1000)<15 and 7000<max(tail)<9000 and d.failed==0,(z,max(tail))
ev=[]; r=p.Radio(ev.append,lambda v:None); r.feed(b"\x01\x02"+data[:632]+data[2*632:]); assert r.garbage==2 and r.lost==5
bad=bytearray(data); bad[3+11+125*0]=0x54; ev=[]; r=p.Radio(ev.append,lambda v:None); r.feed(bad); assert len(ev)==len(bits)-1
# SDP reply: list > record > attr 0x0004 : seq(seq(L2CAP), seq(RFCOMM,12))
proto=bytes.fromhex("350c"+"3503190100"+"3505190003080c"); rec=bytes.fromhex("090004")+proto
rec=b"\x35"+bytes([len(rec)])+rec; assert p.rfcomm_channels(b"\x35"+bytes([len(rec)])+rec)==[12]
assert p.rfcomm_channels(b"\x35\x00")==[]
assert p.show_name("DJI Mic Mini-A1B2C3")=="DJI Mic Mini-****"
print("all ok")
