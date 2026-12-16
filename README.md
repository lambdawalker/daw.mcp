# daw.mcp

Render MIDI on a Windows host from an isolated VM or container. FastAPI accepts MIDI bytes and instrument aliases. Only the host chooses plugins, patches, FX and storage. The default response is stereo PCM WAV with measurements.

## Windows host

Use x64 Python 3.12 and trusted stereo x64 VST3 instruments. Run these PowerShell commands in the checkout.

```powershell
py -3.12 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install --only-binary=":all:" -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

Edit `config.yaml` before starting. Remove unused aliases and set exact local `vst3` paths. Use `plugin_name` to select one instrument inside a bundle. For Windows bundles the host resolves the matching x64 module inside the configured directory. Relative paths resolve beside the config file.

- For GUI samplers, set `state: 'patches\piano.vststate'` and run `& $python save_patch.py piano` on the interactive desktop. Choose the sound, wait for samples to load, then close the editor. Use `--overwrite` to edit an existing capture.
- Alternatively, use `preset` for a local `.vstpreset` or omit both for the factory sound. Optional `defaults` override patch parameters. Use `expose` to allow only selected parameter names, or `[]` to disable tweaks. Omission exposes usable controls.
- Keep the config, patches and plugin directories inaccessible to the VM. Use a dedicated non-admin Windows account. For JSON saves, grant it write access to `C:\MIDIAirlock\renders`. Keep that directory local and private.

```powershell
$env:DAW_API_TOKEN = & $python -c "import secrets; print(secrets.token_urlsafe(32))"
& $python -m uvicorn server:app --host 127.0.0.1 --port 8765 --workers 1 --no-proxy-headers --limit-concurrency 16
```

All endpoints require `Authorization: Bearer <token>`. Provision the same token securely in the agent's environment. The example generates a new token each run. For a VM, bind `--host` to the host-only adapter IP, restrict Windows Firewall to the VM's source IP, and use a trusted TLS certificate with `--ssl-certfile` and `--ssl-keyfile` or a private authenticated tunnel. Keep the port off public interfaces. Run one server instance without reload.

## Agent example

Install `requests` in the guest. Set `DAW_URL` to the host URL, for example `https://midi-host.internal:8765`. The client writes only to its own filesystem.

```python
import json
import os
from pathlib import Path

import requests

url = os.environ["DAW_URL"].rstrip("/")
headers = {"Authorization": "Bearer " + os.environ["DAW_API_TOKEN"]}
options = {
    "channels": {
        "0": "piano",
        "1": {"instrument_id": "strings", "gain_db": -4.0, "pan": 0.25},
    },
    "tail_seconds": 2.0,
    "response_mode": "wav",
}
with Path("take.mid").open("rb") as midi:
    response = requests.post(
        url + "/render",
        headers=headers,
        files={"midi": ("take.mid", midi, "audio/midi")},
        data={"config": json.dumps(options)},
        timeout=(5, 320),
    )
response.raise_for_status()
Path("take.wav").write_bytes(response.content)
print(json.loads(response.headers["X-Audio-Metrics"]))
```

## API

- `GET /health` returns status, sample rate and loaded IDs. `GET /instruments` returns every alias with `loaded` and a `parameters` map. Values are the startup baseline, including configured defaults. Check units, bounds, steps and enum choices before sending overrides.
- `POST /render` accepts the multipart fields above or one JSON object with `midi_base64` alongside the same options. Send exactly one routing mode. Unknown fields, duplicate JSON keys, file destinations and unknown aliases are rejected. Uploaded filenames are ignored.

| Mode | Example options |
| --- | --- |
| One instrument, all channels | `{"instrument_id":"piano"}` |
| One selected channel | `{"instrument_id":"bass","channel":2,"gain_db":-3,"pan":-0.2}` |
| By channel | `{"channels":{"0":"piano","1":"strings"}}` |
| By track | `{"tracks":{"1":"piano","2":{"instrument_id":"strings","pan":0.4}}}` |

Indices start at zero. Track indices include conductor tracks. Channel routes use 0–15. The renderer preserves channel bytes, so configure instruments for omni or the matching channel. Every track contributes tempo and duration. Each selected route gets an independent render and FX pass. Gain spans −96 to +24 dB. Pan is stereo balance from −1 (left) to +1 (right). Add `"parameters":{"piano":{"dynamics":0.8}}` only if that alias exposes the control and value.

`response_mode` defaults to `"wav"`. With `"json"`, the host saves `<uuid>.wav` and returns `{"filename":"…","metrics":{…}}`. No file retrieval endpoint is exposed. The same metrics appear in the HTTP response header `X-Audio-Metrics`. They include pre-limiter peak and overload, final sample peak, full-mix RMS in dBFS, crest factor in dB, silence below −80 dBFS peak, frames, rate and exact duration. Warnings also flag near-silent parts of an ensemble. Measurements precede PCM quantization. Undefined dB values are `null`. RMS is an approximation of loudness, distinct from LUFS.

## Limits and operation

The defaults accept type 0/1 PPQN MIDI up to 1 MiB, 256 tracks, 60,000 events and 16 routes. Each route accepts at most 100 events at one timestamp to accommodate Pedalboard's timing check. SysEx, SMPTE time division and asynchronous type 2 files are rejected. The 180 s maximum includes rests and the tail (default 1 s, maximum 5 s). JSON saves stop at 256 files or 1 GiB. Clean up locally or set either storage limit to zero to disable saves.

One spawned worker loads and warms the instruments at startup. It resets plugins and FX, restores saved state and renders on its main thread. [Pedalboard can internally recreate a native instrument](https://github.com/spotify/pedalboard/blob/v0.9.26/pedalboard/ExternalPlugin.h#L1094-L1106) during `reset()`, so sample reload cost depends on the plugin. The process isolates crashes but has the Windows account's privileges. Trust only locally vetted plugins and patches.

Retry `429` after `Retry-After`. Correct size (`413`) or MIDI/options (`422`) errors before retrying. Check host logs for failed aliases (`503`) or storage (`507`). After a native crash or timeout (`504`), restart the service. Restart after changing patches or config.

For tests, install `requirements-dev.txt` and run `python -m unittest discover -s tests -v`. Set `MDA_VST3` to a built Steinberg `mda-vst3.vst3` bundle for the native integration test. The Windows workflow builds it in the runner workspace.
