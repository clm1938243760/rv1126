"""Patch only USB role and SDIO runtime power on a copy of the current, working screen DTB."""
from __future__ import annotations
import json
from pathlib import Path
from deploy_board import OUT, connect, run

SOURCE = r'''
import datetime,hashlib,json,os,re,shutil,struct,subprocess
from pathlib import Path

def properties(blob):
    _,_,structure,strings=struct.unpack_from('>4I',blob)
    at=structure;stack=[];values={};nodes=set()
    def align(n):return (n+3)&~3
    while True:
        token=struct.unpack_from('>I',blob,at)[0];at+=4
        if token==1:
            end=blob.index(b'\0',at);stack.append(blob[at:end].decode());at=align(end+1)
            nodes.add('/'+'/'.join(x for x in stack if x))
        elif token==2:stack.pop()
        elif token==3:
            length,name=struct.unpack_from('>2I',blob,at);at+=8
            start=strings+name;end=blob.index(b'\0',start)
            values[('/'+'/'.join(x for x in stack if x),blob[start:end].decode())]=blob[at:at+length]
            at=align(at+length)
        elif token==4:continue
        elif token==9:break
        else:raise ValueError('invalid DTB token')
    return nodes,values

env=Path('/boot/bootEnv.txt');before=env.read_bytes()
match=re.findall(rb'(?m)^fdtfile=([^\r\n]+)',before)
assert len(match)==1
old_name=match[0].decode();old=Path('/boot/dtb')/old_name
assert old.is_file()
blob=old.read_bytes();nodes,values=properties(blob)
assert values[('/dsi@22120000/panel@0/display-timings/timing0','hactive')]==struct.pack('>I',368)
assert values[('/dsi@22120000/panel@0/display-timings/timing0','vactive')]==struct.pack('>I',552)
new_name='rockchip/rv1126b-xiaoyu-50ipc-gateway-20261124.dtb'
target=Path('/boot/dtb')/new_name
assert not target.exists(),'target DTB already exists; review instead of overwrite'
stamp=datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
backup=Path('/boot')/('codex-gateway-backup-'+stamp);backup.mkdir(mode=0o700)
shutil.copy2(env,backup/'bootEnv.txt');shutil.copy2(old,backup/old.name)
candidate=backup/'gateway.candidate.dtb';shutil.copy2(old,candidate)
subprocess.run(['fdtput','-t','s',str(candidate),'/usb@21500000','dr_mode','peripheral'],check=True)
subprocess.run(['fdtput','-d',str(candidate),'/mmc@21f60000','cap-power-off-card'],check=True)
new_nodes,new_values=properties(candidate.read_bytes())
changed={key for key in values.keys()|new_values.keys() if values.get(key)!=new_values.get(key)}
assert nodes==new_nodes
assert changed=={('/usb@21500000','dr_mode'),('/mmc@21f60000','cap-power-off-card')},changed
assert new_values[('/usb@21500000','dr_mode')]==b'peripheral\0'
logs=[]
for name,path in [('baseline',old),('candidate',candidate)]:
    process=subprocess.run(['dtc','-I','dtb','-O','dtb','-o',str(backup/(name+'.validated.dtb')),str(path)],capture_output=True,text=True)
    assert process.returncode==0,process.stderr
    (backup/(name+'.dtc.log')).write_text(process.stderr)
    logs.append([re.sub(r'^.*?(?=Warning \()','',line) for line in process.stderr.splitlines()])
assert logs[0]==logs[1],'new DTB warnings'
shutil.copy2(candidate,target)
after,count=re.subn(rb'(?m)^fdtfile='+re.escape(match[0])+rb'(?=\r?$)',('fdtfile='+new_name).encode(),before)
assert count==1 and after.replace(new_name.encode(),old_name.encode(),1)==before
temporary=env.with_name('bootEnv.gateway.tmp')
with temporary.open('xb') as f:f.write(after);f.flush();os.fsync(f.fileno())
shutil.copystat(env,temporary)
assert env.read_bytes()==before
os.replace(temporary,env);os.sync()
data={'backup_dir':str(backup),'old_name':old_name,'new_name':new_name,
      'changed_properties':[list(x) for x in sorted(changed)],'warning_lines':len(logs[0]),
      'candidate_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),
      'bootenv_sha256_after':hashlib.sha256(after).hexdigest(),
      'boot_id_before':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
(backup/'change.json').write_text(json.dumps(data,indent=2))
print(json.dumps(data),flush=True)
'''

if __name__ == '__main__':
    client = connect()
    try:
        result = run(client, 'python3 -', SOURCE)
        (OUT / 'hardware-preparation.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
        assert result['exit_code'] == 0
    finally: client.close()
