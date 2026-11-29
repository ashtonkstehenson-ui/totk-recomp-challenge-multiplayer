"""Build a small native AS graph from the installed game's available skeletal clips."""

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5

from asb import ASB


def native_graph(game, actor):
    source = ASB.from_binary(game.read('AS/Player.root.asb.zs'))
    supported = {
        node['Body']['Animation']
        for node in source.nodes
        if node['Node Type'] == 'SkeletalAnimation'
        and isinstance(node['Body']['Animation'], str)
    }
    clips = sorted(clip for clip in supported if clip.startswith(
        ('Nml_Wait', 'Nml_Lockon', 'Nml_Move_', 'Sword_Attack_', 'Sword_Charge', 'Sword_Lockon',
         'Nml_Jump', 'Nml_Fall', 'Nml_Climb', 'Swim_', 'Glide_', 'Nml_Damage_')
    ))
    if 'Nml_Wait' not in clips or 'Sword_Attack_S1_Advance' not in clips:
        raise RuntimeError('The installed 1.2.1 source does not have the required animation clips.')
    name = actor + '.root'

    def animation_id(clip, label):
        return str(uuid5(NAMESPACE_URL, f'urn:totk-recomp:coop:{name}/{clip}/{label}'))

    commands, nodes = [], []
    for index, clip in enumerate(clips):
        commands.append({
            'Name': clip,
            'Unknown 1': -1.0,
            'Ignore Same Command': False,
            'Interpolation Type': 0,
            'GUID': animation_id(clip, 'command'),
            'Node Index': index,
        })
        nodes.append({
            'Node Index': index,
            'Node Type': 'SkeletalAnimation',
            'No State Transition': True,
            'GUID': animation_id(clip, 'skeletal'),
            'Body': {'Animation': clip, 'Unknown 1': 0, 'Unknown 2': 0, 'Unknown 3': False, 'Unknown 4': 0.0},
        })
    graph = ASB({
        'Metadata': {'Filename': name, 'Version': '0x417', 'HasASNodeBaev': False},
        'Commands': commands,
        'Nodes': nodes,
        'Blackboard': {},
        'Bone Groups': [],
        'Expressions': [],
        'Transitions': [],
        'Valid Tags': [],
        'Partials': [],
    })
    with TemporaryDirectory() as scratch:
        graph.to_binary(scratch)
        data = (Path(scratch) / (name + '.asb')).read_bytes()
    check = ASB.from_binary(data)
    if [command['Name'] for command in check.commands] != clips:
        raise RuntimeError('The animation graph did not round-trip.')
    print(f'{len(clips)} native animation commands in {len(data)} bytes')
    return data
