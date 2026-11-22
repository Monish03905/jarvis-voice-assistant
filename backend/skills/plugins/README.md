# JARVIS plugins

Drop a file or folder here and restart JARVIS. Only install code you trust:
plugins run in-process with the same access as JARVIS itself.

## Single file (legacy)

```python
# backend/skills/plugins/hello.py
def hello(params):
    return f"Hello, {params.get('name', 'Sir')}."

ACTIONS = {"plugin_hello": hello}
```

## Folder with a manifest (recommended)

```
backend/skills/plugins/hello/
  manifest.json
  main.py
```

`manifest.json`:

```json
{
  "name": "Hello plugin",
  "version": "1.0.0",
  "description": "Minimal example.",
  "entry": "main.py",
  "permissions": ["system"],
  "actions": {"plugin_hello": "Say hello"}
}
```

Permissions are labels shown in the HUD. Allowed values: `internet`, `files`,
`apps`, `browser`, `email`, `home`, `system`, `voice`. Unknown permissions make
the manifest invalid, and a broken plugin never blocks the others.

Use GET /api/plugins to see discovered plugins, versions, permissions and errors.
