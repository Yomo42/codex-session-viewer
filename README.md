CODEX SESSION HTML VIEWER

Requirements
------------
Python 3.10 or newer. Tested with Python 3.11.13. No extra Python packages are needed.

Input files and where to find them
----------------------------------
The input ZIP archive must contain one or more Codex session .jsonl files. Codex
usually names these files rollout-\*.jsonl and stores them in date-based folders.
The .jsonl files may be anywhere inside the ZIP; the script searches nested
folders automatically. Other files in the ZIP, including .txt files, are ignored.

On Windows, the default Codex session folder is:

  C:\Users\<your Windows user name>\.codex\sessions\

A convenient way to open it is to paste this into the File Explorer address bar:

  %USERPROFILE%\.codex\sessions

The session files are normally inside year, month, and day subfolders, for example:

  C:\Users\user\.codex\sessions\2026\08\03\rollout-....jsonl

To create an input ZIP, you can ZIP the entire sessions folder, selected date
folders, or selected rollout .jsonl files. The archive does not need to be named
Sessions.zip.

On macOS, the default location is:

  ~/.codex/sessions/

This is normally equivalent to:

  /Users/<your user name>/.codex/sessions/

Codex installations using a custom CODEX_HOME store the sessions folder under
that location instead. For example, the session files would be under:

  <CODEX_HOME>/sessions/

The Python viewer has been tested with Codex session .jsonl files created on
Windows. It has not been tested with .jsonl session files created by the Codex
app or other Codex tools on macOS or Linux, so compatibility with those files is
not guaranteed.

Easy Windows use
----------------
1. Keep convert_sessions.bat and codex_sessions_to_html.py in the same folder.
2. Drag a ZIP containing Codex session .jsonl files, a direct .jsonl file, or a
   folder containing .jsonl files onto convert_sessions.bat.
3. The script creates an HTML file next to the input. Open it in a browser.

Command-line use
----------------
  python codex_sessions_to_html.py Sessions.zip

Choose an output path:
  python codex_sessions_to_html.py Sessions.zip -o MySessions.html

Combine multiple inputs:
  python codex_sessions_to_html.py archive1.zip archive2.zip session-folder -o AllSessions.html

Retain every character in very large tool outputs:
  python codex_sessions_to_html.py Sessions.zip --max-entry-chars 0

What the viewer does
--------------------
- Ignores .txt files.
- Reads Codex rollout .jsonl files from archives, folders, or direct paths.
- Searches recursively through folders and ZIP archives for .jsonl files.
- Shows a readable session timeline without duplicating most event_msg records.
- Omits unreadable encrypted reasoning blobs but shows stored reasoning summaries.
- Provides a dedicated Auto reviews tab with filters for Approved, Denied, and
  Pending/unknown.
- Each review card shows the requested command, the agent's justification, the
  decision, risk level, authorization level, and reviewer rationale.
- Keeps a triggered review with no stored decision as Pending/unknown.
- Produces one standalone HTML file with no web/CDN dependencies.

Privacy
-------
The conversion is local. The script does not use the network. The resulting HTML
contains session content, so protect it as you would protect the original files.
