"""Install the reconstructed client alongside the base game."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from link_client import build as link, digest, machine_code


def install_game(install, host, asb, desktop):
    import assets
    kit = install / 'build-kit'
    reference = json.loads((HERE / 'reference.json').read_text())
    preview = install / 'native-a9977944'
    with tempfile.TemporaryDirectory(prefix='native-setup-', dir=install) as tmp:
        tmp = Path(tmp)
        clang = kit / 'llvm/bin/clang.exe'
        model = tmp / 'model_payload.exe'
        subprocess.run([clang, '-O2', '-municode', '-I', 'runtime/deps/include', HERE / 'model_payload.c',
                        '-L', 'runtime/deps/lib', '-l:libzstd.a', '-o', model], cwd=kit, check=True)
        overlays = tmp / 'mods'
        assets.build(install, kit, overlays, asb, model)
        binary = link(install, host, tmp / 'link')
        (tmp / 'launcher_target.h').write_text('#define INSTALL_DIR L' + json.dumps(str(install)) + '\n', encoding='ascii')
        launcher = tmp / 'Play Native Co-op.exe'
        subprocess.run([clang, '-O2', '-municode', '-mwindows', '-I', tmp, HERE / 'launcher.c', '-o', launcher],
                       cwd=kit, check=True)
        # Refuse an incompatible overlay before switching either the client or the launcher.
        targets = {}
        for rel in reference['assets']:
            target = install / 'mods' / rel
            if target.exists() and digest(target) != reference['assets'][rel]:
                raise ValueError(f'A different mod already uses {target}. Move it aside before installing.')
            targets[target] = overlays / rel
        for name, sha in reference['room'].items():
            file = HERE / 'room' / name
            if digest(file) != sha:
                raise ValueError('The packaged room server was modified: ' + name)
            targets[preview / 'room' / name] = file
        targets[preview / 'host_room.py'] = HERE / 'host_room.py'
        room_start = tmp / 'Host Native Room.cmd'
        # Embedded Python isolates its imports. Add only this release's room folder explicitly.
        room_start.write_text('@echo off\ncd /d "%~dp0"\n"build-kit\\python\\python.exe" -B "native-a9977944\\host_room.py" --install "." %*\nif errorlevel 1 pause\n', encoding='ascii')
        targets[install / room_start.name] = room_start
        targets[install / 'totk-native-a9977944.exe'] = binary
        targets[install / launcher.name] = launcher

        def replace(target, source):
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + '.tmp-' + uuid.uuid4().hex)
            try:
                shutil.copyfile(source, temporary)
                if digest(temporary) != digest(source):
                    raise OSError(f'Copy failed for {target}')
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)

        for target, source in targets.items():
            replace(target, source)
        game = install / 'totk-native-a9977944.exe'
        if machine_code(game) != reference['tested_sections']['.text']:
            raise ValueError('Installed game verification failed.')
        env = dict(os.environ, TOTK_PROFILE_DIR=str(tmp / 'probe-profile'), TOTK_DISCORD_RPC='0')
        subprocess.run([install / launcher.name, '--probe-cfg'], cwd=install, env=env, check=True, timeout=90)
        if desktop:
            if desktop.exists() and digest(desktop) != digest(launcher):
                backup = preview / ('desktop-before-' + digest(desktop)[:12] + '.exe')
                if not backup.exists():
                    replace(backup, desktop)
            replace(desktop, launcher)
            print('Verified desktop launcher', desktop)
        print('Verified native client', digest(game))
        print('Gameplay code', reference['tested_sections']['.text'])
        print('Open', install / launcher.name)
        print('Host with', install / room_start.name)

if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    for key in ('install', 'host', 'asb'):
        ap.add_argument(key, type=Path)
    ap.add_argument('--desktop', type=Path)
    args = ap.parse_args()
    install_game(args.install.resolve(), args.host.resolve(), args.asb.resolve(), args.desktop)
