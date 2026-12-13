"""Explicit Admin-provisioned sensor profiles; existing canonical roster stays intact."""
import json,re
from pathlib import Path
PROFILE_PATH=Path(__file__).resolve().parents[3]/'data/custom-machine-profiles.json'

def profiles():
    if not PROFILE_PATH.exists():return {}
    data=json.loads(PROFILE_PATH.read_text(encoding='utf-8'))
    if not isinstance(data,dict) or len(data)>100:raise ValueError('Invalid custom-machine registry')
    return data

def load_custom(machines):
    for mid,profile in profiles().items():
        if mid in machines or not re.fullmatch(r'MCH-[0-9A-Za-z_-]{3,16}',mid):raise ValueError('Conflicting custom machine identity')
        if profile.get('kind')!='motor' or profile.get('machine_id')!=mid:raise ValueError('Invalid custom sensor profile')
        machines[mid]=profile
