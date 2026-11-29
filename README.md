# TotK Recomp Challenge Multiplayer

Windows setup for **Tears of the Kingdom 1.2.1** with Arnaldolima’s multiplayer rooms and the Recomp plugin support needed by **Challenge Mode 1.8.0**. The installer builds the game on your PC from your own dumps. Get the mod separately from its author and merge it with TKMM.

## What you need

- 64-bit Windows 10 or 11, an x64 CPU with SSE4.2, a GPU with Vulkan 1.3, and about 45 GB free during the build.
- Your own dumped TOTK base game (`.nsp` or `.xci`), the **1.2.1** update (`.nsp`), and your Switch `prod.keys` file.
- [TKMM 2.2.2 for Windows x64](https://github.com/TKMM-Team/Tkmm/releases/tag/v2.2.2).
- [Challenge Mode 1.8.0 for TKMM](https://gamebanana.com/mods/537404). In **Files**, choose **1.8.0t / Only for TKMM**, then extract the `Challenge Mode 1.8.0.tkcl` file.

## Install and merge

1. Download **TotK-Challenge-Multiplayer-Windows-x64.zip** from the [current prerelease](https://github.com/ashtonkstehenson-ui/totk-recomp-challenge-multiplayer/releases/tag/game-v0.5.1-rc3-arnaldo-mp.3). Extract the whole ZIP to a folder and run `TotK-Setup.exe`.
2. Select your base game, 1.2.1 update, and `prod.keys`. Choose a game folder such as `C:\Games\TOTK-Challenge` and start the build. Setup generates the multiplayer figures, sounds, and room tools from your game data. Wait for setup to finish.
3. Open TKMM and use its manual game setup. In **Settings → Application**, enable **Show Advanced Settings** if needed. Under **Game Dump**, set the base game and update paths, set **Keys Folder Path** to the folder holding your `prod.keys`, and select game version **1.2.1**.
4. Under **Settings → Merging**, set **Emulator Mod Folder** to a dedicated folder called `mods\TKMM` inside the game folder you chose. Leave **Use RomfsLiteEX** off.
5. Import `Challenge Mode 1.8.0.tkcl` in TKMM. Open the mod’s **Options**, enable the options marked **[RECOMMENDED]**, and click **Apply Mods**. TKMM writes the merge into your game folder.
6. Launch `totk.exe` from the game folder. The first launch after a new code-mod merge may open a rebuild window before the game starts. Press **F1 → Mods** to check that **TKMM** is enabled and its code plugins are active. Start a fresh save for the Challenge Mode playthrough.

## Update an existing installation

Close the game and room server. Extract the new Windows ZIP into its own setup folder. Open PowerShell there and run the installer against your existing game folder.

    .\python\python.exe -m installer --dest "C:\Games\TOTK-Challenge"

Use the folder that contains your installed totk.exe. Setup uses its existing game data and reapplies the compiled code mods. Both players should use the same release.

On 1.2.1, the game sends live movement, attack animations, body poses, and carried gear to the room. The overlay draws remote players and their equipment using material colors and a simple ground shadow.

## Play in the same room

The .3 prerelease includes opt-in shared physics and field-enemy movement. See the [prerelease notes](https://github.com/ashtonkstehenson-ui/totk-recomp-challenge-multiplayer/releases/tag/game-v0.5.1-rc3-arnaldo-mp.3) for the settings, host command and known limits.

- The host runs `Host TOTK Room.cmd` in the game folder and leaves its window open. It shows the host addresses for your LAN or shared private network. The default TCP port is `5577`.
- Once Link wakes on Great Sky Island, each player opens **F1 → Multiplayer**, picks a name, enters the host address and port, and selects **Connect**. On the host’s own PC use `127.0.0.1:5577`.
- Use the same game version and Challenge Mode options for the same difficulty. The room shares positions, animations, equipment, quest progress, chat, and group challenges. Each player advances their own save, including shrine and story objectives.

## Troubleshooting

- If Challenge Mode stays off, check that TKMM targeted **1.2.1**, the merge contains both `romfs` and `exefs` directly under `mods\TKMM`, and the first-launch rebuild finished.
- The game log is `logs\totk.log` inside the game folder. Setup logs are in `build-cache\work\logs`. A successful start lists **TKMM** as on and logs initialization of both plugins.
- To uninstall, close the game and server and remove the game and setup folders. Copy the game’s `profile` folder somewhere else first if you want to keep your saves.

## Build and credits

This release combines [Arnaldolima’s multiplayer fork, game-v0.5.2](https://github.com/arnaldolima1/totk-recomp/tree/game-v0.5.2) with [Valentderah’s TotK Recomp v0.5.1-rc3](https://github.com/valentderah/totk-pc-recomp/tree/v0.5.1-rc3). Challenge Mode is by Echocolat and contributors. [TKMM](https://tkmm.org/) is by the TKMM Team. [McSharp](https://github.com/BladesawStudios/McSharp/tree/c837ee41217fd5b330ea31cc21448cf4985320f8) decodes the player models during setup.

The compatibility merge, packaging, and validation were prepared with OpenAI Codex (GPT-6). The source is under the [MIT License](LICENSE). See [Third-party notices](THIRD_PARTY_NOTICES.md) for dependency terms.

