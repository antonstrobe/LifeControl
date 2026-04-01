# LifeControl

[![Open GitHub repository](docs/assets/github-project-card.png)](https://github.com/antonstrobe/LifeControl)

Compact local monitoring app for four video streams with underwater-time alerts, per-camera uploads, and a Windows executable build.

## Features

- four camera panels on one screen
- local video upload per camera
- compact operator dashboard
- adjustable underwater threshold
- alert snapshots with timestamps
- Windows `.exe` build with root icon and favicon support

## Run from source

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

The app opens at `http://127.0.0.1:5000`.

## Build Windows executable

```powershell
.\rebuild.ps1
```

The build output is created in `dist\LifeControl.exe`.

## Runtime storage

- source mode: `data\`
- packaged `.exe`: `%LOCALAPPDATA%\LifeControl\data`

## Repository notes

- app entry point: `app.py`
- UI template: `templates/index.html`
- project icon: `icon.ico` and `icon.png`
- GitHub card renderer: `scripts/render_github_project_card.py`
