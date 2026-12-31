import os
import shutil
import subprocess
import sys

def main():
    root_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(root_dir)

    for d in ["build", "dist"]:
        if os.path.exists(d):
            shutil.rmtree(d)

    print("Building Yasumi with PyInstaller...")
    
    # We include server/, core/, bridge/ implicitly because PyInstaller traces imports from run.py.
    # We must explicitly include ui/ and config.yaml as data.
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name", "Yasumi",
        "--windowed",
        "--add-data", f"ui:ui",
        "--add-data", f"config.yaml:.",
        "--noconfirm",
        "run.py"
    ]
    
    result = subprocess.run(cmd)
    
    if result.returncode == 0:
        print("\nBuild successful! Executable is in dist/Yasumi.app")
    else:
        print("\nBuild failed.")
        sys.exit(result.returncode)

if __name__ == "__main__":
    main()
