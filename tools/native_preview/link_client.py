"""Link the native preview with the game and plug-in objects generated on this PC."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess

HERE = Path(__file__).resolve().parent
WRAPPERS = ('f_700083aa68', 'f_700064b264', 'f_7000ab92cc', 'f_7000addbac', 'f_7000b0e5b8',
            'actor_spawn_tick', 'input_poll', 'game_player_armor', 'link_figure_dressed_gear')
EXTRA = ('colgera_gauge_probe', 'coop_life_probe', 'coop_loot_spawn_probe', 'coop_native_look', 'coop_personal_manifest')
PATCHED = {f'main_{n:04}' for n in (74, 80, 96, 110, 125, 142)}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def machine_code(path):
    with path.open('rb') as binary:
        binary.seek(60)
        binary.seek(struct.unpack('<I', binary.read(4))[0])
        if binary.read(4) != b'PE\0\0':
            raise ValueError(f'Invalid PE file {path}')
        _, count, _, _, _, optional, _ = struct.unpack('<HHIIIHH', binary.read(20))
        binary.seek(optional, 1)
        for _ in range(count):
            record = binary.read(40)
            if record[:8].rstrip(b'\0') == b'.text':
                virtual, _, size, start = struct.unpack_from('<IIII', record, 8)
                binary.seek(start)
                return hashlib.sha256(binary.read(min(virtual, size))).hexdigest()
    raise ValueError('Missing executable code section.')


def build(install, host, scratch):
    kit = install / 'build-kit'
    cache = install / 'build-cache/work'
    compile_dir = cache / 'build'
    config = json.loads((install / 'totk-install.json').read_text(encoding='utf-8-sig'))
    if config.get('version') != '1.2.1':
        raise ValueError('This preview requires Tears of the Kingdom 1.2.1.')
    for name, sha in json.loads((HERE / 'host-files.json').read_text()).items():
        if digest(host / name) != sha:
            raise ValueError(f'The package is incomplete or changed at {name}.')
    lines = (compile_dir / 'build.ninja').read_text(encoding='utf8').splitlines()
    def flags(name):
        return next(s.partition(' = ')[2].split() for s in lines if s.startswith(name + ' = '))

    genflags = flags('genflags')
    if '-march=x86-64-v3' not in genflags:
        raise ValueError('This native build needs an x86-64-v3 CPU and the v3 base installation.')
    link = next(s for s in lines if ': link_lib ' in s and 'totk.exe:' in s)
    fields = link.partition(': link_lib ')[2].split(' | ', 1)[0].split()
    objects = [(kit / s).resolve() for s in fields]
    if len(objects) != 400 or any(not obj.is_file() for obj in objects):
        raise ValueError('Expected the cached v3 build with two TKMM code plug-ins. Rebuild with the base installer first.')
    scratch.mkdir(parents=True, exist_ok=True)
    fresh = scratch / 'gen'
    if not fresh.exists():
        shutil.copytree(cache / 'gen', fresh)
    world = (host / 'world-patches.txt').read_text().splitlines()
    old = (cache / 'patches-plugins.txt').read_text(encoding='utf8').splitlines()
    merged = [s for s in old if not s.startswith(('site world_', 'set world_'))] + world
    patch_file = scratch / 'patches.txt'
    patch_file.write_text('\n'.join(merged) + '\n', encoding='utf8')
    plugins = [install / 'mods/TKMM/exefs' / n for n in ('subsdk1', 'subsdk2')]
    if not all(p.is_file() for p in plugins):
        raise ValueError('Enable the 1.2.1 Challenge Mode TKMM merge with its two code plug-ins first.')
    subprocess.run([kit / 'python/python.exe', kit / 'recomp/gen.py', '--exefs', install / 'exefs',
                    '--out', fresh, '--patches', patch_file, '--plugins', ','.join(map(str, plugins)),
                    '--jobs', '2'], cwd=kit, check=True)
    compiler = kit / 'llvm/bin/clang.exe'

    def compile_unit(src, dst, switches):
        subprocess.run([compiler, '-I', fresh, *switches, '-c', src, '-o', dst], cwd=kit, check=True)

    for i, obj in enumerate(objects):
        name = obj.stem
        if obj.parent.name == 'runtime':
            if name == 'modules':
                glue = (compile_dir / 'modules.c').read_text(encoding='utf8')
                defaults = {'default_exefs': (27, 'exefs'), 'default_romfs': (27, 'romfs'),
                            'default_profile': (29, 'profile'), 'port_version': (23, 'native-a9977944')}
                for key, (width, value) in defaults.items():
                    pattern = r'const char rt_' + key + r'\[\] = "[^"\n]*";'
                    glue, count = re.subn(pattern, f'const char rt_{key}[{width}] = "{value}";', glue)
                    if count != 1:
                        raise ValueError(f'Unexpected base installer module setting {key}.')
                glue_file = scratch / 'modules.c'
                glue_file.write_text(glue, encoding='utf8')
                objects[i] = scratch / obj.name
                compile_unit(glue_file, objects[i], flags('rtflags'))
            elif name in ('romfs', 'patches'):
                objects[i] = scratch / obj.name
                compile_unit(host / (name + '.c'), objects[i], flags('rtflags'))
            continue
        module = obj.parent.name
        relative = Path(module) / (name + '.c')
        if name in PATCHED or digest(fresh / relative) != digest(cache / 'gen' / relative):
            objects[i] = scratch / obj.name
            compile_unit(fresh / relative, objects[i], genflags)
    objects.extend(host / (base + '.o') for base in EXTRA)
    response = scratch / 'link.rsp'
    response.write_text(''.join('"' + p.as_posix() + '"\n' for p in objects), encoding='utf8')
    binary = scratch / 'totk.exe'
    subprocess.run([compiler, '-fuse-ld=lld', '-Wl,--stack,16777216,--no-insert-timestamp', '@' + str(response),
                    '-Wl,--whole-archive', host / 'libtotkrt.a', '-Wl,--no-whole-archive', *flags('libs'),
                    *['-Wl,--wrap=' + s for s in WRAPPERS], '-o', binary], cwd=kit, check=True)
    reference = json.loads((HERE / 'reference.json').read_text())
    code_hash = machine_code(binary)
    print('Local native client .text SHA-256', code_hash, flush=True)
    if code_hash != reference['tested_sections']['.text']:
        raise ValueError('Local machine code differs from the last two-window build. The existing game remains active.')
    return binary


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for key in ('install', 'host', 'scratch'):
        p.add_argument(key, type=Path)
    args = p.parse_args()
    build(args.install.resolve(), args.host.resolve(), args.scratch.resolve())
