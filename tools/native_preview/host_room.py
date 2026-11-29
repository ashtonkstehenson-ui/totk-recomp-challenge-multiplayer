"""Start the native room using the host player's configured multiplayer name."""
import argparse
import configparser
from pathlib import Path
import subprocess
import sys

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--install', type=Path, required=True)
    ap.add_argument('--world-host', help='host player name as shown in multiplayer settings')
    args, extra = ap.parse_known_args()
    install = args.install.resolve()
    config = configparser.ConfigParser(interpolation=None, strict=False, allow_no_value=True)
    config.read(install / 'totk.ini', encoding='utf-8-sig')
    host = args.world_host or config.get('multiplayer', 'mp_name', fallback='').strip()
    if not host:
        host = input('Host player name (as shown in multiplayer settings): ').strip()
    if not host:
        ap.error('A host player name is required.')
    server = Path(__file__).resolve().parent / 'room/mp_server_native_qa.py'
    room = install / 'room/native-a9977944.json'
    room.parent.mkdir(exist_ok=True)
    command = "import runpy,sys;from pathlib import Path;p=Path(sys.argv.pop(1));sys.path.insert(0,str(p.parent));sys.argv[0]=str(p);runpy.run_path(str(p),run_name='__main__')"
    return subprocess.call([sys.executable, '-B', '-u', '-c', command, server, '--name', 'Hyrule Co-op', '--host-authority',
                            '--world-host', host, '--port', '5577', '--state', room, *extra], cwd=install)

if __name__ == '__main__':
    raise SystemExit(main())
