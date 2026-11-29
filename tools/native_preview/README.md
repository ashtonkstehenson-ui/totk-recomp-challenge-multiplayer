# Native co-op playtest a9977944

Both players use the attached **TotK-Native-Coop-a9977944-Windows-x64.zip**. This is the native-Link candidate from the last two-window camp test. Both game processes exited normally. Shared physics, bosses, PvP and a full campaign still have open test coverage.

1. Start with the [Windows base installer](https://github.com/ashtonkstehenson-ui/totk-recomp-challenge-multiplayer/releases/tag/game-v0.5.1-rc3-arnaldo-mp.3). Use your own Tears of the Kingdom **1.2.1**, an **x86-64-v3** Windows PC and your TKMM Challenge Mode 1.8.0 merge with both code plug-ins enabled. Keep the installer's build cache.
2. Extract the native co-op ZIP into its own folder and run **Install Native Co-op.cmd**. Enter the game folder containing `totk.exe`. Setup downloads the pinned Python and asset tools, builds the client locally, and checks its gameplay code, room server and six overlay files against the playtest.
3. On the hosting PC, open **Host Native Room.cmd** in the game folder. Both players open **Play Native Co-op.exe** there. Use distinct multiplayer names and enter the host's reachable LAN or private VPN address with port **5577**. The host name in the room must match the host's in-game name. If you already use a room password, start the host command with `--password "your room password"` and configure the same value on both clients.

The reference playtest EXE had SHA-256 `a997794410514128115743bff65ea82fd7a71c4d5480b8f169102eae1403987a`. Its gameplay code section had SHA-256 `7c8906423ed53d3e04c807082700b914ee26b44873c6f209bef99c0aeaa10866`. Setup requires that exact code hash. Local file paths and debug data can change the whole-file hash. The room server SHA-256 is `e9f566e8fc03ef80fa61792642aabf29d58964944630b4e803fb8979d7214128`.

The base game, plug-ins, keys and saves come from each player's installation. The add-on installs beside the existing client and keeps room state in `room/native-a9977944.json`.
