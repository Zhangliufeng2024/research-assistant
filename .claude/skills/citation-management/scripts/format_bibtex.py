#!/usr/bin/env python3
"""
BibTeX Formatter and Cleaner
Format, clean, sort, and deduplicate BibTeX files.
"""

import argparse
import os
import re
import sys
import tempfile
from collections import OrderedDict
from pathlib import Path


class BibTeXFormatter:
    """Format and clean BibTeX entries."""

    BIBTEX_MONTH_MACROS = frozenset({
        'jan', 'feb', 'mar', 'apr', 'may', 'jun',
        'jul', 'aug', 'sep', 'oct', 'nov', 'dec',
    })

    def __init__(self):
        # Standard field order for readability
        self.field_order = [
            'author', 'editor', 'title', 'booktitle', 'journal',
            'year', 'month', 'volume', 'number', 'pages',
            'publisher', 'address', 'edition', 'series',
            'school', 'institution', 'organization',
            'howpublished', 'doi', 'url', 'isbn', 'issn',
            'note', 'abstract', 'keywords'
        ]

    @staticmethod
    def _is_escaped(text: str, index: int) -> bool:
        """Return True if the character at index is preceded by an odd number of backslashes."""
        backslashes = 0
        i = index - 1
        while i >= 0 and text[i] == '\\':
            backslashes += 1
            i -= 1
        return (backslashes % 2) == 1

    def _find_matching_delimiter(self, text: str, open_pos: int) -> int:
        """Find the matching '}' or ')' for the opening delimiter at open_pos."""
        open_char = text[open_pos]
        n = len(text)
        if open_char == '{':
            brace_depth = 1
            for i in range(open_pos + 1, n):
                ch = text[i]
                if ch == '{' and not self._is_escaped(text, i):
                    brace_depth += 1
                elif ch == '}' and not self._is_escaped(text, i):
                    brace_depth -= 1
                    if brace_depth == 0:
                        return i
            return -1

        if open_char == '(':
            brace_depth = 0
            in_quote = False
            for i in range(open_pos + 1, n):
                ch = text[i]
                if ch == '"' and brace_depth == 0 and not self._is_escaped(text, i):
                    in_quote = not in_quote
                elif ch == '{' and not self._is_escaped(text, i):
                    brace_depth += 1
                elif ch == '}' and not self._is_escaped(text, i):
                    brace_depth = max(0, brace_depth - 1)
                elif ch == ')' and brace_depth == 0 and not in_quote:
                    return i
            return -1

        return -1

    def _parse_field_value(self, text: str, pos: int) -> tuple[str, int]:
        """Parse a BibTeX field value (braced, quoted, unbraced, or #-concatenated)."""
        parts: list[str] = []
        n = len(text)

        while pos < n:
            while pos < n and text[pos].isspace():
                pos += 1
            if pos >= n or text[pos] == ',':
                break

            ch = text[pos]
            if ch == '{':
                end = self._find_matching_delimiter(text, pos)
                if end == -1:
                    parts.append(text[pos + 1:])
                    pos = n
                    break
                parts.append(text[pos + 1:end])
                pos = end + 1
            elif ch == '"':
                start = pos + 1
                i = start
                brace_depth = 0
                while i < n:
                    c = text[i]
                    if c == '{' and not self._is_escaped(text, i):
                        brace_depth += 1
                    elif c == '}' and not self._is_escaped(text, i):
                        brace_depth = max(0, brace_depth - 1)
                    elif c == '"' and brace_depth == 0 and not self._is_escaped(text, i):
                        break
                    i += 1
                parts.append(text[start:i])
                pos = i + 1 if i < n else n
            else:
                start = pos
                while pos < n and not text[pos].isspace() and text[pos] not in ',#={}':
                    pos += 1
                atom = text[start:pos]
                if atom:
                    parts.append(atom)
                else:
                    break

            look = pos
            while look < n and text[look].isspace():
                look += 1
            if look < n and text[look] == '#':
                pos = look + 1
                continue
            pos = look
            break

        return ''.join(parts).strip(), pos

    def _parse_fields(self, fields_text: str) -> OrderedDict:
        """Parse all key = value fields inside a BibTeX entry body."""
        fields = OrderedDict()
        pos = 0
        n = len(fields_text)

        while pos < n:
            while pos < n and (fields_text[pos].isspace() or fields_text[pos] == ','):
                pos += 1
            if pos >= n:
                break
            if fields_text[pos] == '%':
                nl = fields_text.find('\n', pos)
                pos = nl + 1 if nl != -1 else n
                continue

            name_start = pos
            while pos < n and (fields_text[pos].isalnum() or fields_text[pos] in '_:-'):
                pos += 1
            field_name = fields_text[name_start:pos].lower()
            if not field_name:
                pos += 1
                continue

            while pos < n and fields_text[pos].isspace():
                pos += 1
            if pos >= n or fields_text[pos] != '=':
                next_comma = fields_text.find(',', pos)
                if next_comma == -1:
                    break
                pos = next_comma + 1
                continue

            pos += 1  # skip '='
            field_value, pos = self._parse_field_value(fields_text, pos)
            fields[field_name] = field_value

        return fields

    def parse_bibtex(self, content: str) -> list[dict]:
        """
        Parse BibTeX content string and extract entries using brace-depth tracking.

        Args:
            content: Raw BibTeX string

        Returns:
            List of entry dictionaries
        """
        entries, _ = self.parse_bibtex_with_directives(content)
        return entries

    def parse_bibtex_with_directives(self, content: str) -> tuple[list[dict], list[str]]:
        """
        Parse BibTeX content string, returning (entries, preserved_directives).

        Preserves @string, @preamble, and @comment blocks in order.
        """
        entries: list[dict] = []
        directives: list[str] = []
        pos = 0
        n = len(content)

        while pos < n:
            at_pos = content.find('@', pos)
            if at_pos == -1:
                break

            # Skip @ inside '%' line comments outside entries
            line_start = content.rfind('\n', 0, at_pos) + 1
            if content[line_start:at_pos].lstrip().startswith('%'):
                nl = content.find('\n', at_pos)
                pos = nl + 1 if nl != -1 else n
                continue

            i = at_pos + 1
            while i < n and content[i].isspace():
                i += 1
            type_start = i
            while i < n and (content[i].isalnum() or content[i] in '_-'):
                i += 1
            entry_type = content[type_start:i].lower()
            if not entry_type:
                pos = at_pos + 1
                continue

            while i < n and content[i].isspace():
                i += 1
            if i >= n or content[i] not in '{(':
                pos = i
                continue

            end_pos = self._find_matching_delimiter(content, i)
            if end_pos == -1:
                pos = i + 1
                continue

            body = content[i + 1:end_pos]
            raw_block = content[at_pos:end_pos + 1]
            pos = end_pos + 1

            if entry_type in ('comment', 'preamble', 'string'):
                directives.append(raw_block)
                continue

            comma_idx = body.find(',')
            if comma_idx == -1:
                continue
            citation_key = body[:comma_idx].strip()
            if not citation_key:
                continue

            fields = self._parse_fields(body[comma_idx + 1:])
            entries.append({
                'type': entry_type,
                'key': citation_key,
                'fields': fields,
                'raw': raw_block,
            })

        return entries, directives

    def parse_bibtex_file(self, filepath: str) -> list[dict]:
        """
        Parse BibTeX file and extract entries.

        Args:
            filepath: Path to BibTeX file

        Returns:
            List of entry dictionaries
        """
        try:
            with open(filepath, encoding='utf-8') as f:
                content = f.read()
        except Exception as e:
            print(f'Error reading file: {e}', file=sys.stderr)
            return []

        return self.parse_bibtex(content)

    def format_entry(self, entry: dict) -> str:
        """
        Format a single BibTeX entry.

        Args:
            entry: Entry dictionary

        Returns:
            Formatted BibTeX string
        """
        lines = [f'@{entry["type"]}{{{entry["key"]},']

        # Order fields according to standard order
        ordered_fields = OrderedDict()

        # Add fields in standard order
        for field_name in self.field_order:
            if field_name in entry['fields']:
                ordered_fields[field_name] = entry['fields'][field_name]

        # Add any remaining fields
        for field_name, field_value in entry['fields'].items():
            if field_name not in ordered_fields:
                ordered_fields[field_name] = field_value

        # Format each field
        max_field_len = max(len(f) for f in ordered_fields.keys()) if ordered_fields else 0

        for field_name, field_value in ordered_fields.items():
            # Pad field name for alignment
            padded_field = field_name.ljust(max_field_len)
            if field_name == 'month' and field_value.lower() in self.BIBTEX_MONTH_MACROS:
                lines.append(f'  {padded_field} = {field_value.lower()},')
            else:
                lines.append(f'  {padded_field} = {{{field_value}}},')

        # Remove trailing comma from last field
        if ordered_fields and lines[-1].endswith(','):
            lines[-1] = lines[-1][:-1]

        lines.append('}')

        return '\n'.join(lines)

    def fix_common_issues(self, entry: dict) -> dict:
        """
        Fix common formatting issues in entry.

        Args:
            entry: Entry dictionary

        Returns:
            Fixed entry dictionary
        """
        fixed = entry.copy()
        fields = fixed['fields'].copy()

        # Fix page ranges (single hyphen to double hyphen)
        if 'pages' in fields:
            pages = fields['pages']
            # Replace single hyphen with double hyphen if it's a range
            if re.search(r'\d-\d', pages) and '--' not in pages:
                pages = re.sub(r'(\d)-(\d)', r'\1--\2', pages)
                fields['pages'] = pages

        # Remove "pp." from pages
        if 'pages' in fields:
            pages = fields['pages']
            pages = re.sub(r'^pp\.\s*', '', pages, flags=re.IGNORECASE)
            fields['pages'] = pages

        # Fix DOI (remove URL prefix if present)
        if 'doi' in fields:
            doi = fields['doi']
            doi = doi.replace('https://doi.org/', '')
            doi = doi.replace('http://doi.org/', '')
            doi = doi.replace('doi:', '')
            fields['doi'] = doi

        # Fix author separators (semicolon or ampersand to 'and')
        if 'author' in fields:
            author = fields['author']
            author = author.replace(';', ' and')
            author = author.replace(' & ', ' and ')
            # Clean up multiple 'and's
            author = re.sub(r'\s+and\s+and\s+', ' and ', author)
            fields['author'] = author

        fixed['fields'] = fields
        return fixed

    def deduplicate_entries(self, entries: list[dict]) -> list[dict]:
        """
        Remove duplicate entries based on DOI or citation key.

        Args:
            entries: List of entry dictionaries

        Returns:
            List of unique entries
        """
        seen_dois = set()
        seen_keys = set()
        unique_entries = []

        for entry in entries:
            doi = entry['fields'].get('doi', '').strip()
            key = entry['key']

            # Check DOI first (more reliable)
            if doi:
                if doi in seen_dois:
                    print(f'Duplicate DOI found: {doi} (skipping {key})', file=sys.stderr)
                    continue
                seen_dois.add(doi)

            # Check citation key
            if key in seen_keys:
                print(f'Duplicate citation key found: {key} (skipping)', file=sys.stderr)
                continue
            seen_keys.add(key)

            unique_entries.append(entry)

        return unique_entries

    def sort_entries(self, entries: list[dict], sort_by: str = 'key', descending: bool = False) -> list[dict]:
        """
        Sort entries by specified field.

        Args:
            entries: List of entry dictionaries
            sort_by: Field to sort by ('key', 'year', 'author', 'title')
            descending: Sort in descending order

        Returns:
            Sorted list of entries
        """
        def get_sort_key(entry: dict) -> str:
            if sort_by == 'key':
                return entry['key'].lower()
            elif sort_by == 'year':
                year = entry['fields'].get('year', '9999')
                return year
            elif sort_by == 'author':
                author = entry['fields'].get('author', 'ZZZ')
                # Get last name of first author
                if ',' in author:
                    return author.split(',')[0].lower()
                else:
                    return author.split()[0].lower() if author else 'zzz'
            elif sort_by == 'title':
                return entry['fields'].get('title', '').lower()
            else:
                return entry['key'].lower()

        return sorted(entries, key=get_sort_key, reverse=descending)

    def format_file(self, filepath: str, output: str = None,
                   deduplicate: bool = False, sort_by: str = None,
                   descending: bool = False, fix_issues: bool = True) -> None:
        """
        Format entire BibTeX file.

        Args:
            filepath: Input BibTeX file
            output: Output file (None for in-place)
            deduplicate: Remove duplicates
            sort_by: Field to sort by
            descending: Sort in descending order
            fix_issues: Fix common formatting issues
        """
        print(f'Parsing {filepath}...', file=sys.stderr)
        try:
            with open(filepath, encoding='utf-8') as f:
                content = f.read()
        except Exception as e:
            print(f'Error reading file: {e}', file=sys.stderr)
            return

        entries, directives = self.parse_bibtex_with_directives(content)

        if not entries and not directives:
            print('No entries found', file=sys.stderr)
            return

        print(f'Found {len(entries)} entries', file=sys.stderr)

        # Fix common issues
        if fix_issues:
            print('Fixing common issues...', file=sys.stderr)
            entries = [self.fix_common_issues(e) for e in entries]

        # Deduplicate
        if deduplicate:
            print('Removing duplicates...', file=sys.stderr)
            original_count = len(entries)
            entries = self.deduplicate_entries(entries)
            removed = original_count - len(entries)
            if removed > 0:
                print(f'Removed {removed} duplicate(s)', file=sys.stderr)

        # Sort
        if sort_by:
            print(f'Sorting by {sort_by}...', file=sys.stderr)
            entries = self.sort_entries(entries, sort_by, descending)

        # Format entries
        print('Formatting entries...', file=sys.stderr)
        formatted_blocks = list(directives) + [self.format_entry(e) for e in entries]

        # Write output atomically
        output_content = '\n\n'.join(formatted_blocks) + '\n'

        output_file = Path(output or filepath)
        tmp_path: str | None = None
        try:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=str(output_file.parent),
                prefix=f'.{output_file.name}.',
                suffix='.tmp',
                delete=False,
            ) as f:
                tmp_path = f.name
                f.write(output_content)
            os.replace(tmp_path, output_file)
            print(f'Successfully wrote {len(entries)} entries to {output_file}', file=sys.stderr)
        except Exception as e:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            print(f'Error writing file: {e}', file=sys.stderr)
            sys.exit(1)


def main():
    """Command-line interface."""
    parser = argparse.ArgumentParser(
        description='Format, clean, sort, and deduplicate BibTeX files',
        epilog='Example: python format_bibtex.py references.bib --deduplicate --sort year'
    )

    parser.add_argument(
        'file',
        help='BibTeX file to format'
    )

    parser.add_argument(
        '-o', '--output',
        help='Output file (default: overwrite input file)'
    )

    parser.add_argument(
        '--deduplicate',
        action='store_true',
        help='Remove duplicate entries'
    )

    parser.add_argument(
        '--sort',
        choices=['key', 'year', 'author', 'title'],
        help='Sort entries by field'
    )

    parser.add_argument(
        '--descending',
        action='store_true',
        help='Sort in descending order'
    )

    parser.add_argument(
        '--no-fix',
        action='store_true',
        help='Do not fix common issues'
    )

    args = parser.parse_args()

    # Format file
    formatter = BibTeXFormatter()
    formatter.format_file(
        args.file,
        output=args.output,
        deduplicate=args.deduplicate,
        sort_by=args.sort,
        descending=args.descending,
        fix_issues=not args.no_fix
    )


if __name__ == '__main__':
    main()

