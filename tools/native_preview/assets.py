"""Recreate the native peer's six overlays from the player's 1.2.1 installation."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
from bisect import bisect_left
from copy import deepcopy
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5

import oead
import zstandard


def decode(data):
    if data[:4] != b'YB\x07\x00':
        raise ValueError('Expected a 1.2.1 little-endian BYML document.')
    return oead.byml.from_binary(data[:2] + b'\x04\x00' + data[4:])


def encode(document):
    b = bytes(oead.byml.to_binary(document, False, 4))
    return b[:2] + b'\x07\x00' + b[4:]


def typed(value):
    if isinstance(value, list):
        return oead.byml.Array([typed(item) for item in value])
    if not isinstance(value, dict):
        return value
    numeric = {'$S32': oead.S32, '$U32': oead.U32, '$F32': oead.F32}
    if len(value) == 1 and next(iter(value)) in numeric:
        key, number = next(iter(value.items()))
        return numeric[key](number)
    return oead.byml.Hash({k: typed(v) for k, v in value.items()})


def edit(document, operations):
    for path, *replacement in operations:
        parent = document
        for key in path[:-1]:
            parent = parent[key]
        if replacement:
            parent[path[-1]] = typed(replacement[0])
        else:
            del parent[path[-1]]
    return document


def actor_archives(read, members, recipe):
    names = set(recipe['members']) | {entry[0] for entry in recipe['edit'].values()}
    donors = {name: members(read(f'Pack/Actor/{name}.pack.zs')) for name in names}
    actor = {}
    for name, select in recipe['members'].items():
        donor = donors[name]
        keys = select['only'] if 'only' in select else donor.keys() - set(select['except'])
        for key in keys:
            actor[key] = donor[key]
    for key, (donor, member) in recipe['aliases'].items():
        actor[key] = donors[donor][member]
    for key, (donor, member, ops) in recipe['edit'].items():
        actor[key] = encode(edit(decode(donors[donor][member]), ops))

    def archive():
        writer = oead.SarcWriter(oead.Endianness.Little)
        for name, contents in actor.items():
            writer.files[name] = contents
        return bytes(writer.write()[1])

    native = archive()
    for key, ops in recipe['peer_equipment'].items():
        actor[key] = encode(edit(decode(actor[key]), ops))
    return native, archive()


def graph(read, scratch):
    from asb import ASB
    from simple_graph import native_graph

    class Source:
        pass
    game = Source()
    game.read = read
    proxy = ASB.from_binary(native_graph(game, 'CoopLinkProbe'))
    link = ASB.from_binary(read('AS/Player.root.asb.zs'))
    events = {}
    for node in link.nodes:
        body = node.get('Body', {})
        clip = body.get('Animation')
        if node['Node Type'] != 'SkeletalAnimation' or not isinstance(clip, str) or not clip.startswith('Sword_Attack_'):
            continue
        for index in body.get('Events', []):
            holds = link.nodes[index]['Body']['Event'].get('Hold Events', [])
            hits = [e for e in holds if e['Name'] == 'AtCollision']
            if hits and all(e['Name'] not in ('ReleaseReinsL', 'ReleaseReinsR') for e in holds):
                events.setdefault(clip, []).append(hits)
    nodes = deepcopy(proxy.nodes)
    for node in list(nodes):
        clip = node['Body'].get('Animation')
        hits = events.get(clip)
        if hits and all(track == hits[0] for track in hits):
            index = len(nodes)
            node['Body']['Events'] = [index]
            nodes.append({'Node Index': index, 'Node Type': 'Event', 'No State Transition': True,
                          'GUID': str(uuid5(NAMESPACE_URL, f'urn:totk-recomp:coop:collision:{clip}')),
                          'Body': {'Event': {'Trigger Events': [], 'Hold Events': deepcopy(hits[0])}}})
    animation = ASB({'Metadata': {'Filename': proxy.filename, 'Version': hex(proxy.version),
                                   'HasASNodeBaev': proxy.has_asnode_baev},
                     'Commands': proxy.commands, 'Nodes': nodes, 'Blackboard': proxy.blackboard,
                     'Bone Groups': proxy.bone_groups, 'Expressions': proxy.expressions,
                     'Transitions': proxy.transitions, 'Valid Tags': proxy.valid_tags, 'Partials': proxy.partials})
    animation.to_binary(str(scratch))
    return (scratch / (proxy.filename + '.asb')).read_bytes()


def model(original, kit, scratch, compressor):
    import bfres
    name = 'Link.Link_RaulSkin.bfres'
    packed = scratch / (name + '.mc')
    packed.write_bytes(original)
    subprocess.run([kit / 'bin/mcsharp/mcsharp-cli.exe', packed, scratch], check=True)
    source = (scratch / name).read_bytes()
    output = bytearray(source)

    def fields(fmt, offset):
        return struct.unpack_from('<' + fmt, source, offset)

    reader = bfres.Reader(source)
    model_array, model_dict = fields('QQ', 0x28)
    for model_index, _ in enumerate(reader.dict_keys(model_dict)):
        start = model_array + 120 * model_index
        if source[start:start + 4] != b'FMDL':
            raise ValueError('Unexpected model record.')
        shape_array, shape_dict = fields('QQ', start + 40)
        for shape_index, _ in enumerate(reader.dict_keys(shape_dict)):
            shape = shape_array + 96 * shape_index
            if source[shape:shape + 4] != b'FSHP':
                raise ValueError('Unexpected shape record.')
            meshes, = fields('Q', shape + 24)
            for lod in range(source[shape + 0x5b]):
                mesh = meshes + 56 * lod
                sub, = fields('Q', mesh)
                count, = fields('I', mesh + 44)
                if fields('H', mesh + 52) != (1,) or fields('II', sub) != (0, count) or count == 0:
                    raise ValueError('Unexpected index buffer.')
                struct.pack_into('<I', output, mesh + 44, 0)
                struct.pack_into('<I', output, sub + 4, 0)
    body = scratch / 'model-body'
    body.write_bytes(output[:fields('I', 0x1c)[0]])
    payload = scratch / 'model-payload'
    subprocess.run([compressor, body, payload], check=True)
    start = original.index(b'FMSH', 12)
    header = original[:12] + payload.read_bytes()
    return header + bytes(-len(header) % 4) + original[start:]


def build(install, kit, output, asb_dir, compressor):
    sys.path[:0] = [str(kit / 'tools'), str(asb_dir), str(Path(__file__).resolve().parent)]
    from link_figure import RomFS, sarc_members, zstd_dicts
    root = RomFS(install / 'romfs')
    dictionaries = zstd_dicts(root)
    merge = install / 'mods/TKMM/romfs'

    def read(path):
        overlay = merge / path
        frame = overlay.read_bytes() if overlay.is_file() else root.read(path)
        if frame is None:
            raise FileNotFoundError(path)
        dictionary = dictionaries.get(zstandard.get_frame_parameters(frame).dict_id)
        with zstandard.ZstdDecompressor(dict_data=dictionary).stream_reader(frame) as data:
            return data.read()

    here = Path(__file__).resolve().parent
    spec = json.loads((here / 'actor.json').read_text())
    hashes = json.loads((here / 'reference.json').read_text())['assets']
    def write(path, data, level=None):
        if level is not None:
            data = zstandard.ZstdCompressor(level=level).compress(data)
        if hashlib.sha256(data).hexdigest() != hashes[path]:
            raise ValueError(f'{path} differs from the tested overlay. Check your game version and TKMM merge.')
        dest = output / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        print('Verified', path, flush=True)

    packs = actor_archives(read, sarc_members, spec)
    for name, pack, level in zip(('NativeGuest', 'PeerEquipment'), packs, (10, 8)):
        write(f'{name}/romfs/Pack/Actor/CoopLinkProbe.pack.zs', pack, level)
    for name, (base, ops) in spec['tables'].items():
        path = f'RSDB/{name}.Product.121.rstbl.byml.zs'
        rows = decode(read(path))
        names = [r['__RowId'] for r in rows]
        if 'CoopLinkProbe' in names:
            raise ValueError('The TKMM database already contains the native peer.')
        donor = next(r for r in rows if r['__RowId'] == base)
        row = edit(oead.byml.Hash(dict(donor.items())), ops)
        where = bisect_left(names, 'CoopLinkProbe') if names == sorted(names) else len(names)
        rows.insert(where, row)
        write('NativeGuest/romfs/' + path, encode(rows), 10)
    with TemporaryDirectory() as temp:
        scratch = Path(temp)
        write('NativeGuest/romfs/AS/CoopLinkProbe.root.asb.zs', graph(read, scratch), 10)
        original = root.read('Model/Link.Link_RaulSkin.bfres.mc')
        write('NativeGuest/romfs/Model/CoopLinkProbe_VisualAlias.Link_RaulSkin.bfres.mc',
              model(original, kit, scratch, compressor))
    root.rom.close()
