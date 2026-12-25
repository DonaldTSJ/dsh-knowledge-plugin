"""Create and inspect a DSH bundle without running third-party lifecycle hooks."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def main():
    manifest = json.loads((ROOT / 'package.json').read_text(encoding='utf-8'))
    files = {'package.json', *manifest['files']}
    icon = manifest['icon'].removeprefix('./')
    if (icon not in files or Path(icon).parent != Path('assets')
            or (ROOT / 'assets').resolve() != ROOT / 'assets'):
        raise SystemExit('Invalid plugin icon')
    if any(not (ROOT / name).is_file() or (ROOT / name).is_symlink() for name in files):
        raise SystemExit('Invalid release file list')
    if any(Path(name).name != name or not name.endswith(('.js', '.py', '.md', '.yml', '.txt', '.json'))
           for name in files - {icon}):
        raise SystemExit('Invalid release file list')
    revision = hashlib.sha256((ROOT / icon).read_bytes()).hexdigest()[:12]
    if icon != f'assets/knowledge-book.{revision}.svg':
        raise SystemExit('Plugin icon filename does not match its content')
    if manifest['dsh']['bundle']['patch'].removeprefix('./') not in files:
        raise SystemExit('Missing DSH bundle entry')
    for name in sorted(files):
        if name.endswith('.js'):
            subprocess.run(['node', '--check', name], cwd=ROOT, check=True)
        elif name.endswith('.py'):
            compile((ROOT / name).read_bytes(), name, 'exec')
    dest = ROOT / 'dist'
    dest.mkdir(exist_ok=True)
    basename = f"{manifest['name']}-{manifest['version']}.tgz"
    npm = shutil.which('npm')
    if not npm:
        raise SystemExit('Node.js and npm are required')
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        subprocess.run([npm, 'pack', '--ignore-scripts', '--silent', '--pack-destination', tmp],
                       cwd=ROOT, check=True)
        archive = Path(tmp) / basename
        with tarfile.open(archive, 'r:gz') as bundle:
            expected = {'package/' + name for name in files}
            if len(bundle.getmembers()) != len(expected) or set(bundle.getnames()) != expected:
                raise SystemExit('Archive differs from the explicit package.json file list')
            for item in bundle.getmembers():
                if not item.isfile() or item.size > 1_000_000:
                    raise SystemExit('Unexpected archive entry: ' + item.name)
                data = bundle.extractfile(item).read()
                if data != (ROOT / item.name.removeprefix('package/')).read_bytes() or b'\0' in data:
                    raise SystemExit('Unexpected file content: ' + item.name)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.replace(dest / basename)
    (dest / (basename + '.sha256')).write_text(f'{digest}  {basename}\n', encoding='ascii', newline='\n')
    print(f'Verified {len(files)} files. SHA-256 {digest}')


if __name__ == '__main__':
    main()
