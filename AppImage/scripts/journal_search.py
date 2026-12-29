"""Recent journal lines that mention some words, read without a shell.

The words come from log messages, health reasons and notification payloads, so
they are matched in Python and never reach a command line."""
import re
import subprocess


def matching_lines(keywords, since, limit, exclude=None, timeout=5):
    """The last `limit` lines of this boot's journal, since `since`, that
    contain any of `keywords` (case-insensitive) and do not match `exclude`."""
    words = [str(word) for word in keywords or () if word]
    if not words or limit <= 0:
        return ''
    # Keep ATA device prefixes (ata1.00, SATA) without capturing every
    # mention of a database or metadata. Other keywords remain literal.
    ata_patterns = {
        'ata': r'\b(?:lib|[ps])?ata(?=\b|[0-9_])',
        'sata': r'\bsata(?=\b|[0-9_])',
    }
    patterns = [ata_patterns.get(word.lower(), re.escape(word)) for word in words]
    pattern = re.compile('|'.join(patterns), re.IGNORECASE)
    try:
        output = subprocess.run(
            ['journalctl', '-b', '0', '--since', since, '--no-pager', '-n', '500'],
            capture_output=True, text=True, errors='replace', timeout=timeout,
        ).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return ''
    found = [line for line in output.splitlines()
             if pattern.search(line) and not (exclude and exclude.search(line))]
    return '\n'.join(found[-limit:]).strip()
