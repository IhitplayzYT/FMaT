# FMaT — MP3 Tagger

FMaT is a terminal app for reviewing and organizing MP3 files. It helps you find the correct song and artist metadata, add optional version identifiers, write ID3 tags, and rename each file to match its metadata.

## Summary

For each MP3, FMaT reads any existing title and artist tags and makes a search query from the tags or filename. It searches Apple iTunes and MusicBrainz, displays matching recordings, and lets you edit the title, artist, and identifiers before applying changes. Cover art may be shown beside search results when the optional image dependencies are installed.

FMaT is a local, interactive utility: you review each proposed change before applying it. Search results require an internet connection; editing tags and renaming files operate on the selected local files.

## Why use it?

MP3 collections often have inconsistent filenames and incomplete or incorrect ID3 metadata. FMaT brings lookup, manual correction, tag writing, and consistent naming into one keyboard-driven workflow, including for batches of files.

## Features

- Search iTunes and MusicBrainz for song, artist, and album matches.
- Edit the ID3 title and artist fields before saving.
- Select common identifiers such as `Live`, `Remix`, `Acoustic`, and `Instrumental`, or add your own.
- Preview the resulting filename as you edit.
- Process one MP3 or a directory, with an option to include subdirectories.
- Skip files and return to them later in the same session.
- Avoid overwriting an existing file by adding a numeric suffix when needed.
- Optionally display cover art for search results.

## Requirements

- Python 3.10 or newer
- A terminal that supports Textual's interface
- Internet access for music searches and artwork

## Installation

Clone or download this repository, then install its Python dependencies:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
```

The requirements include Pillow and `textual-image` for cover art. If those optional image packages are unavailable, tagging and search still work without the artwork preview.

## Usage

Run FMaT on the current directory:

```bash
python mp3tagger.py
```

Pass a directory or a single MP3 file:

```bash
python mp3tagger.py ~/Music/Unsorted
python mp3tagger.py ~/Music/track.mp3
```

Include MP3s in all subdirectories:

```bash
python mp3tagger.py ~/Music/Unsorted --recursive
```

The short form `-r` is also supported. FMaT gathers matching `.mp3` files and opens the review screen. Select a search result to fill in its title and artist, or type values manually. Choose identifiers, check the filename preview, then apply or skip the file.

### Keyboard controls

| Key | Action |
| --- | --- |
| `Ctrl+S` or `F2` | Write tags, rename the file, and move to the next unfinished file |
| `Ctrl+N` or `F3` | Skip the current file |
| `Enter` in the search field | Search both providers |
| `F5` | Repeat the current search |
| `Ctrl+F` or `F4` | Focus the search field |
| `Tab` / `Shift+Tab` | Move between panes |
| `Esc` | Switch to pane navigation; use arrow keys or `h`/`j`/`k`/`l`, then `Enter` to focus a pane |
| `Ctrl+Q` | Quit |
| `Space` in identifiers | Toggle an identifier |

## Filename format

FMaT creates filenames from the title, artist, and selected identifiers:

```text
SongTitle-ArtistName-Remix_Live.mp3
```

Spaces and punctuation in these parts are normalized for the filename. Multiple artist names are joined with `+`, and multiple identifiers are joined with `_`. Empty parts are omitted. If that filename already exists, FMaT adds a number, for example `SongTitle-ArtistName(1).mp3`.

## Pros and considerations

### Pros

- Combines metadata lookup, editing, and renaming in one workflow.
- Supports both automatic suggestions and manual entry.
- Keeps a live filename preview and avoids clobbering a same-named file.
- Handles batches and recursive directory scans.
- Uses freely accessible iTunes and MusicBrainz search endpoints.

### Cons

- Search quality depends on the filename or existing tags and on provider catalog matches; results should be reviewed.
- Searches and artwork previews need network access, and providers may be slow or unavailable.
- Applying changes writes metadata and renames the original file in place; make a backup if you need an easy rollback.
- The tool currently supports MP3 files only.
- This is a terminal UI, not a graphical desktop application.

## Dependencies

The Python package requirements are listed in [`requirements.txt`](requirements.txt): Textual for the interface, Mutagen for ID3 metadata, and optional image packages for artwork rendering.

## License

This project is licensed under the GNU General Public License version 3. See [`LICENSE`](LICENSE) for the complete license text.
