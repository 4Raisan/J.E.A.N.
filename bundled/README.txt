Small dependency files for a built package are placed in this folder.
uv.exe or uv goes in bundled/uv. Wheels for keyring and websockets go in bundled/wheels.
The package script fills them. A source checkout still repairs those tools by downloading them.
