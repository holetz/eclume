import importlib.util, sys
R="server/tests/"
sys.path.insert(0,R)
def load(name,file):
    s=importlib.util.spec_from_file_location(name,R+file); m=importlib.util.module_from_spec(s); sys.modules[name]=m; s.loader.exec_module(m); return m
_c=load("repo_conftest","conftest.py")
globals().update({k:v for k,v in vars(_c).items() if not k.startswith("__")})
load("repo_pairs","test_writer_pairs.py")
