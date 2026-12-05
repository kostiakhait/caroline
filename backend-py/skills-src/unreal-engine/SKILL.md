---
name: unreal-engine
description: Use for any work with Unreal Engine (UE projects, porting from or building for UE). If the work needs UE and this computer has none, offer the user to install it, and on a yes install it yourself as ordinary work.
---

# Unreal Engine

## Is it here
`unreal_status` (tool group dev-tools) lists the engines. Use the one the project asks for
(`EngineAssociation` in the .uproject), else the newest.

## Not here: offer, then install
Ask the user once, plainly: Unreal Engine is free to download, takes about 50-100 GB, and needs their Epic Games
account. Say how much disk is free. On "no", say what cannot be done without it. On "yes", do the whole install
yourself with your shell and desktop tools, like any other task:

- **Windows:** `winget install -e --id EpicGames.EpicGamesLauncher --accept-package-agreements --accept-source-agreements`,
  then start the launcher and open `com.epicgames.launcher://ue/library`.
- **macOS:** download the Epic Games Launcher dmg from https://www.unrealengine.com/download, install it into
  /Applications, start it, open the Unreal Engine library.
- **Linux:** there is no launcher: Epic offers the prebuilt engine zip at https://www.unrealengine.com/linux after
  sign-in; download it in the browser and unpack it into ~/UnrealEngine.

The user signs in themselves (never ask for the Epic password in chat) and accepts Epic's license themselves. Then
you add the engine version (the one the project asks for, else the newest; for building a Ferret game see the
`ferret-unreal-build` skill), start Install, and watch it: set a reminder, check progress, report when it is done.
Confirm with `unreal_status`.

## Working with it
Prefer headless runs: `"<UnrealEditor-Cmd>" <project.uproject> -run=pythonscript -script=<file.py> -unattended -nosplash`,
and `Engine/Build/BatchFiles/RunUAT` to package. Read the log in the project's `Saved/Logs`. At most 8 CPU cores
for builds and cooks.

For a Ferret game: `ferret-unreal-porting` (UE level to Ferret), `ferret-unreal-build` (Ferret game to UE).
