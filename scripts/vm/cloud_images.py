#!/usr/bin/env python3
"""The official cloud images ProxMenux creates virtual machines from.

Each image is described in cloud_images.json: its download address, or the
directory where its distribution publishes it with a name that changes on
every build, and the checksum file the distribution publishes next to it.
This helper lists the images for an architecture, resolves one to its file
and expected checksum, and verifies a downloaded file against it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import urllib.parse
import urllib.request

CATALOG = Path(__file__).resolve().with_name('cloud_images.json')
ALGORITHMS = {'sha256': 64, 'sha512': 128}
TIMEOUT = 30


def images():
    return json.loads(CATALOG.read_text(encoding='utf-8'))['images']


def fetch(url, limit=4 * 1024 * 1024):
    if not url.startswith('https://'):
        raise ValueError(f'Not an https address: {url}')
    with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
        return response.read(limit).decode('utf-8', 'replace')


def version_key(name):
    return [int(part) if part.isdigit() else part for part in re.split(r'(\d+)', name)]


def newest(listing, pattern):
    """The newest file of a directory listing whose name matches the pattern."""
    names = set(re.findall(r'href="(?:\./)?(' + pattern + r')"', listing))
    if not names:
        raise ValueError(f'No file matching {pattern} in the listing')
    return max(names, key=version_key)


def expected_hash(text, filename, algo):
    """The checksum of a file in a checksum list, in the GNU form ("HASH  NAME"
    or "HASH *NAME"), the BSD form ("SHA256 (NAME) = HASH"), or a file that
    holds only the hash."""
    size = ALGORITHMS[algo]
    found = []
    for line in text.splitlines():
        line = line.strip()
        bsd = re.fullmatch(r'(SHA256|SHA512) \((.+)\) = ([0-9a-fA-F]+)', line)
        if bsd:
            if bsd.group(1).lower() == algo and bsd.group(2) == filename:
                found.append(bsd.group(3))
            continue
        gnu = re.fullmatch(r'([0-9a-fA-F]+)\s+\*?(.+)', line)
        if gnu and gnu.group(2).strip() == filename:
            found.append(gnu.group(1))
    if not found:
        bare = [line.strip() for line in text.splitlines() if re.fullmatch(r'[0-9a-fA-F]+', line.strip())]
        if len(bare) == 1:
            found = bare
    found = {value.lower() for value in found if len(value) == size}
    if len(found) != 1:
        raise ValueError(f'No single {algo} checksum for {filename}')
    return found.pop()


def resolve(image_id, arch, get=fetch):
    image = next((item for item in images() if item['id'] == image_id), None)
    if image is None or arch not in image['arch']:
        raise ValueError(f'Unknown image {image_id} for {arch}')
    spec = image['arch'][arch]
    algo = spec['algo']
    if algo not in ALGORITHMS:
        raise ValueError(f'Unsupported checksum {algo}')
    if 'url' in spec:
        url = spec['url']
        directory = url.rsplit('/', 1)[0] + '/'
    else:
        directory = spec['index']
        listing = get(directory)
        url = urllib.parse.urljoin(directory, newest(listing, spec['pattern']))
    filename = url.rsplit('/', 1)[1]
    if 'sums' in spec:
        sums_url = spec['sums']
    elif 'sums_suffix' in spec:
        sums_url = url + spec['sums_suffix']
    else:
        sums_url = urllib.parse.urljoin(directory, newest(listing, spec['sums_pattern']))
    return {'id': image['id'], 'name': image['name'], 'user': image['user'], 'packages': image['packages'],
            'url': url, 'file': filename, 'algo': algo, 'hash': expected_hash(get(sums_url), filename, algo),
            'firmware': 'uefi' if arch == 'arm64' or '-uefi-' in filename else 'bios'}


def file_hash(path, algo):
    digest = hashlib.new(algo)
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    sub = parser.add_subparsers(dest='action', required=True)
    listed = sub.add_parser('list')
    listed.add_argument('--arch', required=True)
    resolved = sub.add_parser('resolve')
    resolved.add_argument('image')
    resolved.add_argument('--arch', required=True)
    verified = sub.add_parser('verify')
    verified.add_argument('file')
    verified.add_argument('--algo', required=True, choices=sorted(ALGORITHMS))
    verified.add_argument('--hash', required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == 'list':
            for image in images():
                if args.arch in image['arch']:
                    print(f"{image['id']}\t{image['name']}\t{image['user']}\t{image.get('cpu', '')}")
        elif args.action == 'resolve':
            print(json.dumps(resolve(args.image, args.arch)))
        else:
            return 0 if file_hash(args.file, args.algo) == args.hash.lower() else 1
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
