"""Synthetic test of the project's actual GATE command. Uses no models or task data."""
import ast
import csv
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
def gate_text(path):
    node = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.Assign)
                and getattr(n.targets[0], 'id', None) == 'GATE')
    return ast.literal_eval(node.value)

def examples():
    header = 'id,zone,note\n'
    head = ['id', 'zone', 'note']
    table = header+'1,A,ok\n'
    cases = {}
    for cap in (1, 5, 203):
        for label, record in [('short','2,B'), ('extra','2,B,abc,def'), ('unclosed','2,B,"lost'), ('trailing','2,B,"xx"oops')]:
            cases[f'corruption_{label}_{cap}'] = (table+'1,A,ok\n'*(cap-1)+record,head,True)
    for column in head:
        cases['duplicate_'+column] = ('id,zone,note,'+column+'\n1,A,ok,2\n',head,True)
    cases['missing_header'] = ('id,zone\n1,B',head,True)
    cases['header_only'] = (header,head,True)
    for label, normal in [('ordinary',table),('blank lines',table+'\n\n'),('empty note',table+'2,B,'),('quoted commas',table+'2,B,"12,34"'),('newline',table+'2,B,"one\ntwo"'),('escaped',table+'2,B,"he said ""ok"""'),('bom','\ufeff'+table),('crlf',table.replace('\n','\r\n')),('notes','my heading\n'+table),('case distinct','id,zone,note,ID\n1,B,None,2'),('reordered','zone,note,id\nA,test,1'),('extra field','id,zone,note,price\n1,B,None,5')]:
        cases['valid_'+label] = (normal,head,False)
    cases['unspecified'] = ('a,b,c\n1,2',[],False)
    cases['partial'] = ('id,zone,optional\n1,2',['id','zone'],False)
    return cases

def trial(path,branch):
    cases = examples()
    with tempfile.TemporaryDirectory(dir=HERE) as directory:
        paths, includes, specs, labels = [], {}, {}, {}
        archive = str(pathlib.Path(directory)/'example.zip')
        paths.append(archive)
        includes[archive] = []
        with zipfile.ZipFile(archive,'w') as z:
            for n, (name, (data,columns,verdict)) in enumerate(cases.items()):
                member = f'r{n:03d}.csv'
                z.writestr(member,data)
                includes[archive].append(member)
                loose = str(pathlib.Path(directory)/member)
                pathlib.Path(loose).write_bytes(data.encode())
                paths.append(loose)
                for label in (loose,archive+'!'+member):
                    specs[label] = {'columns':columns}
                    labels[label] = (name,verdict)
        command = [sys.executable, '-c',gate_text(path),json.dumps(paths),json.dumps(includes),json.dumps(specs),'check-members']
        if branch:
            command.append('check-csv')
        result = subprocess.run(command,capture_output=True,text=True,check=True)
        issues = json.loads(result.stdout.split('GATE')[-1])
        return {key:(name,want,any(key in line for line in issues)) for key,(name,want) in labels.items()}

def test_csv_integrity():
    on = trial(HERE.parent/'harness.py',True)
    off = trial(HERE.parent/'harness.py',False)
    for title, outcome in [('switch_off',off),('switch_on',on)]:
        print(title,'TP FP TN FN',*[sum((w,g)==x for _,w,g in outcome.values()) for x in [(1,1),(0,1),(0,0),(1,0)]])
    assert sum(w and g for _,w,g in off.values())==4
    assert all(w==g for _,w,g in on.values())
if __name__ == '__main__':
    test_csv_integrity()


def test_alias(tmp_path):
    gate = gate_text(HERE.parent/'harness.py')
    for path, allowed in [('A/out', True), ('B/out', False), ('A/out/nested', False)]:
        src = tmp_path/'A/out/area.csv'
        src.parent.mkdir(parents=True,exist_ok=True)
        src.write_text('id,zone\n1,A')
        dest = tmp_path/'other'/path/'area.csv'
        cmd = [sys.executable,'-c',gate,json.dumps([str(src),str(dest)]),'{}','{}','safe-alias']
        result = subprocess.run(cmd,check=True,capture_output=True,text=True)
        assert dest.exists() == allowed
        assert ('[MISSING]' in result.stdout) != allowed


def test_independent_inputs(tmp_path):
    import openpyxl
    from workbook_probe import audit
    path = tmp_path/'calc.xlsx'
    spec = tmp_path/'probes.json'
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Data'
    ws.append([10,4,5])
    cases = [dict(input='Data!'+ref, value=v, output='Data!D1', expected=y)
             for ref,v,y in [('A1',12,80), ('B1',5,75), ('C1',4,56)]]
    for formula, count in [('=(A1+B1)*C1',0), ('=(A1+4)*C1',1), (70,3)]:
        ws['D1'] = formula
        wb.save(path)
        archive = tmp_path/'deliver.zip'
        with zipfile.ZipFile(archive,'w') as z:
            z.write(path,path.name)
        for p in (path,archive):
            orig = p.read_bytes()
            name = str(p)+('::calc.xlsx' if p == archive else '')
            spec.write_text(json.dumps([dict(c,file=name) for c in cases]))
            report = audit(spec,[str(p)])
            assert p.read_bytes()==orig
            assert report['checked']==3 and len(report['issues'])==count
            assert audit(spec,[])['skipped']==3
