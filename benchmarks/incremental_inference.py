import json, tempfile, time, statistics, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.graph_cache import cached_graph, FILENAME
from cloneparity.inference import python_graph

def run(files, roots, edited, runs=5):
    with tempfile.TemporaryDirectory() as d:
        build=lambda: python_graph(files,roots)
        fresh=[]; warm=[]; inc=[]
        _, s=cached_graph(d,files,'python',roots,build,incremental_python=True)
        assert s['stored'] and s['facts_stored'],s
        for i in range(runs):
            # edit one file, change a non-import expression, leave all other files unchanged
            files[edited] += b'\n# edit ' + str(i).encode() + b'\n'
            t=time.perf_counter(); g=build(); fresh.append(time.perf_counter()-t)
            t=time.perf_counter(); h,s=cached_graph(d,files,'python',roots,build,incremental_python=True); inc.append(time.perf_counter()-t)
            assert s['parsed_files']==1 and s['reused_facts']==len(files)-1 and g.edges==h.edges and g.issues==h.issues,(s,len(files))
            t=time.perf_counter(); h,s=cached_graph(d,files,'python',roots,build,incremental_python=True); warm.append(time.perf_counter()-t)
            assert s['status']=='hit' and g.edges==h.edges and g.issues==h.issues
        return {'files':len(files),'source_bytes':sum(map(len,files.values())),'runs':runs,'full_ms':statistics.median(fresh)*1000,'incremental_ms':statistics.median(inc)*1000,'exact_hit_ms':statistics.median(warm)*1000,'speedup':statistics.median(fresh)/statistics.median(inc),'cache_bytes':(Path(d)/FILENAME).stat().st_size}

# real requests package; sources are read without importing package code
import importlib.metadata
try:
    dist=importlib.metadata.distribution('requests')
    files={'src/'+str(f):Path(dist.locate_file(f)).read_bytes() for f in dist.files if str(f).startswith('requests/') and str(f).endswith('.py')}
    print('requests',dist.version, json.dumps(run(files,['src'],'src/requests/models.py',20)))
except importlib.metadata.PackageNotFoundError: pass
# synthetic 2,000 modules with a known chain and non-import AST workload
n=2000
files={f'm{i}.py':(f'import m{(i+1)%n}\n'+'\n'.join(f'def f{j}(x):\n    return x * {j+1} + 1' for j in range(24))+'\n').encode() for i in range(n)}
print('synthetic',json.dumps(run(files,['.'],'m100.py',5)))
