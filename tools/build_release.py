"""Build a reproducible source ZIP from the explicit release allowlist."""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def release_files(root=ROOT):
    result = []
    for line in (root / 'release-files.txt').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        relative = PurePosixPath(line)
        if relative.is_absolute() or '..' in relative.parts or '\\' in line or ':' in line:
            raise ValueError(f'Unsafe release path: {line}')
        path = root.joinpath(*relative.parts)
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f'Missing or external release file: {line}')
        if line in result:
            raise ValueError(f'Duplicate release path: {line}')
        result.append(line)
    return sorted(result)


def build(output, root=ROOT):
    version = (root / 'VERSION').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?', version):
        raise ValueError('VERSION must contain a semantic version.')
    names = release_files(root)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    basename = f'vidbox-downloader-{version}'
    archive = output / f'{basename}-source.zip'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as package:
        for name in names:
            entry = zipfile.ZipInfo(f'{basename}/{name}', date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            package.writestr(entry, root.joinpath(*PurePosixPath(name).parts).read_bytes())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = archive.with_suffix(archive.suffix + '.sha256')
    checksum.write_text(f'{digest}  {archive.name}\n', encoding='ascii')
    return archive, checksum


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    args = parser.parse_args()
    archive, checksum = build(args.output)
    print(archive)
    print(checksum)
