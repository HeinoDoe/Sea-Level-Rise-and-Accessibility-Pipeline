# Setup on Windows

About 15 minutes, most of it waiting for the installer.

## Python environment

Install [Miniforge](https://github.com/conda-forge/miniforge/releases). It uses conda-forge as
the default channel, which is the easiest way to get a working GDAL on Windows. Then, in the
*Miniforge Prompt*:

```powershell
cd path\to\Sea-Level-Rise-and-Accessibility-Pipeline
conda env create -f environment.yml
conda activate slr
pip install -e .
```

`pip install -e .` makes `import slr` work from anywhere in the project.

Check that it worked:

```powershell
python -c "import rasterio, geopandas, osmnx; print('ok')"
```

Silent install, for a new machine without the installer window:

```powershell
$exe = "$env:TEMP\Miniforge3.exe"
Invoke-WebRequest "https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Windows-x86_64.exe" -OutFile $exe
Start-Process $exe -ArgumentList "/S","/InstallationType=JustMe","/AddToPath=0","/RegisterPython=0","/D=$HOME\miniforge3" -Wait
```

> Recent Miniforge versions have `mamba` built into `conda` (conda 23 and newer), so there is
> no separate `mamba.exe` any more. Use `conda`.

> `conda run -n slr python -c "..."` cannot take a script with several lines. Put the code in
> a file, or call the Python of the environment directly:
> `$HOME\miniforge3\envs\slr\python.exe`.

## No GPU needed

Nothing in this pipeline uses a GPU. GDAL, rasterio, geopandas, scikit-image and
osmnx/networkx all run on the processor, so the CUDA toolkit is not needed.

## VS Code (optional)

Useful extensions: **Python** + **Pylance** (Microsoft), **Ruff** (Astral) for linting, and
**YAML** (Red Hat) for the files in `config/`. Select the `slr` environment as the Python
interpreter.
