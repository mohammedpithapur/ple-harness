import time
import pytest
import engineering_jobs as jobs
from test_auto_replay import cable

@pytest.mark.parametrize("case",["ok","wrong","unit","duplicate","identity","omitted","reversed"])
def test_partial(tmp_path,case):
    job=cable()
    path=tmp_path/"issued.csv"
    data="C,96,A,8,V"
    if case=="wrong": data="C,96,A,80,V"
    if case=="unit": data="C,96,A,8,mV"
    if case=="duplicate": data+="\n"+data
    if case=="identity": data="X,96,A,8,V"
    path.write_text("id,available_A,available_A_unit,drop_V,drop_V_unit\n"+data)
    if case=="omitted": path.write_text("id,available_A,available_A_unit\nC,96,A")
    job["bindings"]=[dict(file=str(path),result="/available_A",unit="A",atol=0,rtol=0,
                         key="id",item="C",column="drop_V" if case=="reversed" else "available_A",
                         unit_column="available_A_unit")]
    result=jobs.audit_jobs([job],[str(path)],["electrical"],time.monotonic()+3,
                           {"electrical":["/available_A","/drop_V"]})
    assert bool(result["verified"])==(case=="ok")
    if case=="wrong": assert result["failed"]==1
    assert len(job["bindings"])==1
