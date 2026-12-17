"""Stage only the MIT-licensed SPI transport and base, separate from UART pyuartsi."""
from hashlib import sha256
from pathlib import Path

REVISION = '4a5b8dd60cfee75026ae3f226e989e8395a25e6b'
FILES = {
    'pyuartsi/spi_tsi.py': 'f5148a98385e7ecec3bcf208dc8e1375068a6511d70d68a52fe61e019f897f4c',
    'pyuartsi/tsi.py': '98944dd7b7095dd0d4241c5fc9fa83960c48690ab30af970afcd9e327ca60fcc',
    'LICENSE': '0f02b20c097328e6bd729ec598d47e15adf056b6084233e42f40a36bf927e2ad',
}


def verify(root):
    for name, digest in FILES.items():
        file = root / Path(name).name
        if file.is_symlink() or sha256(file.read_bytes()).hexdigest() != digest:
            raise ValueError(f'SPI client pin mismatch for {name}')


if __name__ == '__main__':
    import base64
    import subprocess
    from bench import path

    root = path('runtime/doihead_tsi')
    root.mkdir(exist_ok=True, parents=True)
    for name, digest in FILES.items():
        dest = path(root / Path(name).name)
        if not dest.exists():
            url = f'repos/doihead/pyuartsi/contents/{name}?ref={REVISION}'
            data = base64.b64decode(subprocess.check_output(['gh', 'api', url, '--jq', '.content'], timeout=30))
            if sha256(data).hexdigest() != digest:
                raise ValueError(f'wrong source for {name}')
            with dest.open('xb') as out:
                out.write(data)
    verify(root)
    print('Pinned doihead/pyuartsi', REVISION)
