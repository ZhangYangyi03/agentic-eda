# -*- coding: utf-8 -*-
import sys, json, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agentic import physflow
t0=time.time()
r = physflow.run_design(r"D:\eda\bench\src\lfsr16.v", "lfsr16", r"D:\eda\flowtest")
print(json.dumps({k:v for k,v in r.items() if k!="artifacts"}, ensure_ascii=False)[:2500])
print("SECONDS", round(time.time()-t0,1))
