# daw.mcp

Compose, record and mix on a Windows host with an AI agent on another machine. Studio and the agent edit the same saved arrangement. The host controls project access, plugins, patches, recording and storage. The original MIDI-to-WAV API also works independently.

## Studio

Start [the host](#windows-host), then choose **Studio → Open demo song → Play**. *Afterglow* has eight bars of keys, bass, drums, pluck and pad. It plays even with an empty plugin library. Use **+** next to the project name to start another song.

![Afterglow in Studio with five tracks, a piano roll and the track inspector](docs/studio.png)

### Work with an AI

1. Select **Share with AI** on a project you want the agent to work on. Host-created projects start private. Agent-created projects start shared and appear in the project selector.
2. Choose **Server → Copy new AI link** and give the entire [invitation](#connect-an-ai-agent) to a trusted agent. An agent with an active session can already see shared projects. Return to **Studio** to see its edits.
3. Try asking *“Open Afterglow. Add a new trumpet track answering the keys in bars 5–8. Use an enabled SWAM trumpet if available. Otherwise sketch the part with a built-in sound and suggest a suitable plugin. Render the last four bars and check for clipping.”*
4. To let the agent control your current Studio playback, turn on **AI playback** in the shared project. It permits play, pause, seek and stop while the project is open. Switching projects or leaving Studio turns it off. The agent cannot start a recording or select an output device.

Sharing gives **all invited sessions on this host** read, edit and render access, including recordings and undo history. **Shared with AI → Make private** blocks subsequent agent access. An existing download cannot be recalled. Only the host can share or delete a project. Use the pencil by the project name to rename or delete it.

### Record, arrange and mix

| Task | Controls |
| --- | --- |
| Import | Drop a MIDI or audio file onto the arrangement or choose **Import**. Material starts at the playhead. The browser converts supported compressed formats to PCM WAV. |
| Record | Choose the red **Record** button for microphone, computer keyboard or Web MIDI input. Select a compatible track first or record onto a new track. Use headphones for overdubs and **Stop** to save. Browser and device permissions apply. |
| Arrange | Drag clips to move them, drag their right edges to resize, or use **S** to split at the playhead. **Ctrl+D** duplicates a clip. **Delete** removes the selection. Place markers, choose snap spacing and set loop boundaries in beats. |
| Write MIDI | Select a clip and click in the piano roll to draw. Drag notes or their ends to move or resize. Right-click to erase. Adjust velocity, transpose or quantize. Choose a built-in sound or enabled VST in the inspector. Live preview retrieves exposed VST parameters automatically. With preview off, choose **Load controls**. |
| Edit a track's VST | Click the instrument name in the track header, the pencil in the mixer or **Edit VST** in the inspector. The native editor opens on the host with the track's saved sound and control values. Close it, audition the draft, then choose **Save & use on track**. This creates a new alias and assigns it only to that track. **Undo** restores the previous assignment and controls. |
| Resize Studio | Drag the dividers beside the track list and inspector or above the piano roll, mixer and history tabs. The timeline fills the remaining space. Each tab remembers its own height in this browser. Focus a divider and use the arrow keys for fine adjustments, or hold **Shift** for larger steps. Double-click a divider or press **Enter** to reset it. |
| Mix | Set volume, pan, mute, solo and master level in **Mixer**. The inspector adds three-band EQ, compression, delay, reverb and volume automation. Audio clips have gain, source offset and fades. |
| Enter exact values | Click a mixer, inspector or velocity readout once, or tab to it. Type a number such as **-3.25** or use **↑** and **↓**. **Enter**, **Tab** or clicking away saves a valid edit. **Esc** cancels. Peak meters show measured audio levels and are read-only. |
| Compare | **Space** plays or pauses. **History** identifies changes by host or AI. **Ctrl+Z** undoes the most recent change and **Ctrl+Shift+Z** redoes it. Use Command on macOS. |
| Export | Choose a full WAV mix, a loop range, an isolated WAV stem from the selected track, or a type 1 MIDI file. A stem ignores mute and solo. Loop exports omit the tail. |

### Real-time playback

**Live preview** starts when Studio opens a project. Playback stays stopped. The Python worker loads a separate instance for each VST3 track, including muted tracks. The rest of the library stays idle. Track headers and mixer strips show a clock while queued, an amber spinner while loading, and a green check when the instrument is ready. Hover over a warning to see which sound needs attention.

Choose **Server → Parallel loads** to adjust how many instruments start together. Studio uses this limit when opening projects and when an edit adds or replaces several VST tracks. As each instrument finishes, the next queued track can start. Tracks that already have their sound keep the same instance. Set the limit to **1** for serial loading if a sample library needs more memory or struggles with simultaneous starts.

1. Press **Play** at any time. As soon as the audio connection opens, the playhead advances with the audio clips, built-in sounds and ready VSTs. Queued and loading tracks stay silent. Each VST joins at the current beat with the active MIDI controls and held notes. Earlier notes that have ended are skipped. If every audible track is loading, the song can start in silence. **Stop** cancels a pending play request.
2. Browser audio is the default. To select an audio interface, change the buffer size or enable keyboard input, use the sliders beside **Live preview**, then choose **Connect**. Start at **256 frames**. Browser output queues up to 48 ms of audio at 48 kHz with 256-frame blocks. Hover over the status bar counters for current timing.
3. Select a MIDI track, then play your keyboard or click the piano roll. With computer keys enabled, use **A W S E D F T G Y H U J K O L P** for C4 through E5. This takes over the **S** shortcut while connected. The split button still works. Choose **Record** to save a take.
4. Move the mixer faders, adjust exposed VST parameters or edit the arrangement during playback. Shared agent edits also take effect as they arrive. To have the agent start and stop playback, enable **AI playback** separately.
5. Switching dashboard tabs pauses playback, releases held notes and turns off **AI playback**. The audio device and loaded VSTs stay open, and pending loads continue. Studio ignores computer and MIDI keyboard input until you return.
6. **Panic** stops playback and releases held notes. Turn **Live preview** off to release the instruments and audio device, then back on to retry. Opening another project starts a new preview.

The status bar reports buffer size, processing load, late blocks and output dropouts. **Late** counts blocks whose audio processing took longer than the audio they contain. **Dropouts** counts audio output underruns. Try 512 or 1024 frames if you hear gaps. If playback is stable, 128 or 64 can improve responsiveness. At 48 kHz, 256 frames span 5.33 ms. Actual key-to-speaker latency also includes input, driver, queue and plugin delays. Recording uses the browser's clock and has no automatic hardware latency compensation.

Only one local Studio tab can run the real-time engine at a time. It follows the host sample rate, **Maximum parts** and **Maximum events** and accepts up to 256 MiB of referenced PCM sources. Every track counts, including muted tracks. The device must support stereo at the selected rate. On Linux, direct output requires the system PortAudio library. On Windows, the sounddevice wheel includes PortAudio. If an installed ASIO driver is missing from the list, set `$env:SD_ENABLE_ASIO = '1'` before starting the host to request the ASIO-enabled build.

Live preview uses one process per VST track so loading another instrument can continue alongside playback. **Parallel loads** limits simultaneous starts. Each active process also uses memory after loading. Missing, failed or timed-out instruments stay silent with a warning on their tracks. Correct the sound or turn **Live preview** off and back on to retry. A plugin that crashes or stalls after joining the mix can still interrupt the session. Importing a large source or rebuilding effect chains can also briefly interrupt audio.

With **Live preview** off, **Play** renders the arrangement before playback. **Live mix** prepares separate channels for browser faders, pan, mute and solo. WAV exports use the offline host master. Exports and agent audio streams still require all requested instruments to load successfully. Real-time playback can run past the WAV duration limit.

Each project uses one tempo and a quarter-note beat starting at zero. MIDI tempo changes are converted to positions that preserve elapsed time at the project tempo. Audio plays at its source speed. To audition a long piece, set a shorter loop or raise **Settings → Maximum duration**. The render limits apply to each bounce, including its tail. Live mix allows 256 MiB of decoded channels at a time.

Studio saves each edit to `.studio/studio.sqlite3` on the host, separately from the settings, whitelist and saved render directory. Back up this directory with the host stopped. Studio retains up to 32 versions per project and 512 MiB of compressed history in total. It allows 100 projects, up to 64 tracks per project and 1 GiB of stored audio across the host. Each project accepts up to 256 audio sources of up to 128 MiB and 30 minutes each. Removing a clip keeps its source available for reuse and undo. Deleting a project releases its sources.

### Agent API

After exchanging the invitation, use the session bearer token for `GET /studio` (instructions and a working edit example), `GET /studio/schema` (field definitions) and `GET /studio/projects` (shared projects). Append the paths below to `/studio/projects/{id}`. Each write requires the current revision. If another editor changed the song, the host rejects the entire edit with `409`. Read the new version and reconcile before retrying.

| Request | Result |
| --- | --- |
| `GET /summary` or `GET /tracks/{track_id}` | Inspect the arrangement or one detailed track. Use the project URL itself for the full document. |
| `POST /edit`, `POST /undo`, `POST /redo` | Apply a batch of up to 256 operations, or step through saved history. |
| `POST /audio` or `POST /midi` | Send raw PCM WAV or MIDI with `X-Revision` and optional `X-Start-Beat`. |
| `GET /transport` or `POST /transport` | Check playback status or queue an audition with the host's permission. When active, `realtime` reports the live revision, frames per block, late blocks and dropouts. |
| `POST /stream` | Receive stereo PCM progressively, at maximum speed by default. |
| `POST /analyze` | Compute measurements on the host and receive just JSON. |
| WebSocket `/listen` | Preview a mix or stem while editing it. Each audio block carries its revision and beat. |
| `POST /render` or `GET /midi` | Download the mix, a stem or an excerpt with measurements, or export MIDI. |

### Audio previews for Codex CLI

Share the song in Studio and send Codex the usual **Copy new AI link** URL. The invitation opens with a guide to HTTP streaming, live WebSocket previews and audio analysis. It explains how to review a song longer than the WAV export limit and get the Python client from the same host. A request such as “Compare the brass and master for bars 8–16, lower the trumpet by 2 dB, then check those bars again” can run entirely on the agent computer and the Python host. Chrome can stay closed. The agent preview uses its own playhead and never opens a device. **AI playback** still controls permission to play on your speakers.

The **Server → Render activity** panel shows remote previews, including the current revision and beat. Make the project private to stop further delivery. A preview can run alongside local playback and a WAV export. Each uses separate plugin instances and consumes additional CPU and memory.

See the [Python client and streaming protocol](docs/agent-audio.md) for a working example, formats, analysis methods, limits and proxy setup.

## Windows host

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) on x64 Windows. The launchers use the pinned Python 3.12 environment and install locked dependencies on first run.

### Start the host

Run `.\run-server.bat` on Windows or `./run-server.sh` in a POSIX shell. This starts the renderer and opens its private dashboard in one command. The older `run-admin` scripts are shortcuts for the same host. Run just one launcher. Stop both listeners with Ctrl+C.

The renderer reads the whitelist at startup **without loading any VSTs**. The **Server** tab shows the API address, instrument states, load progress and durations, the current render and the last 40 API requests. Use **Copy new AI link** to replace any unused invitation. Active sessions continue. Keep the private dashboard link and operator token on the host.

- **Idle** instruments are enabled and load on first use. A render loads only its required instruments and reuses them on subsequent requests. Choose **Load** to prepare one manually, for example before a large job.
- **Parallel loads** controls how many new instruments can initialize together per live session, agent preview or offline render. Auto uses 60% of available logical CPUs, rounded to the nearest whole number with a minimum of one. Choose 1–8 to limit memory pressure. The dashboard saves `parallel_loads` in `config.yaml`. This is separate from approval checks in **Plugin library**.
- **Queued** and **Loading** show work in progress. The progress bar covers the requested batch. **Ready** means the instrument is warm. **Failed** includes a reason and a retry action. A timed-out process can affect other instruments it owns.
- **Render activity** shows the current aliases and recent request status codes and durations. The host excludes request bodies, headers and credentials from this view.

The render API listens on one private IPv4 address on port `8765` by default. The dashboard has its own credential and stays on `127.0.0.1:8766`. Use `--admin-port 0` for a free dashboard port or `--no-browser` to open the private console link yourself. The VM's API token cannot administer the host.

### Render settings

Open **Settings** in the private dashboard and choose **Save changes**. A running render finishes with its original settings. The next request uses the saved values without restarting the server. **Restore defaults** fills the form for review. **Discard changes** reloads the saved values.

- **Maximum duration** limits the length of the output WAV in seconds. The default is 180 and the maximum is 600. Count the entire MIDI timeline, including unselected tracks, trailing rests and the audio tail. For a five-minute MIDI file with the default one-second tail, enter **301** or more. The preview shows how much MIDI fits.
- **Maximum tail** caps the extra audio after the MIDI ends. The default tail is the smaller of one second and this cap. Set the cap to zero to omit the tail.
- **Render timeout** limits elapsed processing time, including any first-use instrument loads. The default is 300 seconds and the maximum is 3600. Increase this if a large arrangement takes too long to process.
- **Audio output** sets the sample rate, WAV bit depth, peak ceiling and optional limiter release. A sample rate change releases warm instruments. They reload on demand.
- **MIDI input** controls the upload size and the number of events and parts. **Saved renders** controls file count and total bytes for JSON responses. A zero value for either storage limit disables new saves and keeps existing files.

If a Studio request exceeds the part or event limit, choose **Review limits** on the Studio message or on the failed request in **Server → Render activity**. In **Settings → MIDI input**, choose **Use required values**, review the host-wide changes and choose **Save changes**. Retry playback or the export. Existing higher values stay intact.

- **Maximum parts** defaults to 16 and supports up to 64. A Studio WAV counts each included track in the requested range, even if several use the same VST. An isolated stem uses one part.
- **Maximum events** defaults to 60,000 and supports up to 150,000. Studio counts note-on and note-off separately, plus MIDI messages such as expression, pitch bends and sustain. A shorter WAV range may help.
- **Live preview and agent previews** count all loaded tracks and events. A shorter preview alone does not reduce the load. An agent can request selected tracks for a partial preview.

The host stores render settings and parallel loads in `config.yaml`. The independent `instruments.yaml` holds enabled and disabled aliases, plugins, patches, parameters and effects. A fresh checkout can start without either file. Each is created on its first change. The launcher splits an existing combined `config.yaml` automatically before startup, preserving the original in `config.yaml.bak`. It stops if the migration would overwrite a conflicting library or backup. Keep these local files private.

### Plugin library

Choose **Plugin library** to manage access. Enabling and disabling instruments only updates `instruments.yaml`. You can edit render settings while a plugin check is in progress.

1. Search by plugin, vendor, alias, category or description. **Scan folders** shows the search locations. On Windows, choose **Scan all drives** there to include nonstandard locations on local fixed disks. The scan skips network drives, links, junctions and inaccessible directories. To include custom local folders in regular scans, set `$env:DAW_VST3_DIRS = 'D:\Audio\VST3;E:\Synths'` before launching. Use `:` as the separator on POSIX.
2. Select a trusted stereo x64 instrument, choose its API alias, and click **Add to whitelist**. Discovery reads VST3 metadata without executing plugin code. Confirmation runs the plugin in a temporary worker under your Windows account. A plugin that fails its check stays disabled. Plugins that declare themselves as effects are view-only. Legacy VST2 DLLs are outside this host's scope.
3. To enable several instruments, select rows using the shortcuts below or click **Select all** to select available matches in the current filter. Selections persist across searches, up to the 64-instrument whitelist limit. Click **Enable selected**, review paths and edit the suggested aliases, then **Check and enable**. Each approved selection runs in the background. The dashboard saves successful entries together and lists any failures. A stale scan or conflicting alias stops the batch without saving.
4. **Remove from whitelist** revokes the alias and keeps the installation intact. Its configuration moves to `disabled_instruments` for restoration, including the patch and FX. You can remove the last instrument. The running renderer checks for edits every second and before every authenticated render request. Changes apply after any current render finishes. Use `GET /instruments` to verify loaded status.

#### Browse and inspect plugins

The left panel has two searchable grids. **Categories** groups plugins by function, such as Reverb, EQ and Synth. **Developers** groups them by manufacturer. Select several tiles in one grid to include any of those values. Switch grids to narrow the results further. For example, select **Reverb**, then **Developers → IK Multimedia**. The counts reflect the other filters. **Clear** resets both grids and leaves the library search and type filter alone.

The **Description** column previews each plugin. Select a row to read the full text, category tags, developer and version in **Plugin details**. A VST3 can belong to several categories. The dashboard reads subcategories from the installed manifest and collects additional metadata from the plugin when you open its editor or successfully check an instrument. Ordinary scans never load native code. Missing details use the offline catalog when the name matches. Hover over a developer to see its source. Catalog suggestions do not grant render access.

Choose **Open VST** in **Plugin details** or the row's context menu. Review the path and confirm **Open editor** only for a trusted installation. The window opens on the host desktop in a separate process. This works for effects and instruments, including plugins outside the whitelist. For a shell with several available plugins, choose a member when prompted and open it. Native windows require an interactive desktop. If the plugin has no editor, the dashboard lists up to 128 readable parameters and their initial values for inspection.

Close the native window to finish. You can keep browsing and checking other plugins while it is open. The dashboard starts a fresh instance for inspection and leaves saved patches, the renderer and the whitelist alone. Use **Saved instruments** to save sounds. Metadata read from a running plugin is kept in the admin session for that installation.

### Configured VST instruments

1. Enable the VST in **Plugin library**. Open **Saved instruments → New instrument**, select the enabled plugin and enter a unique alias such as `cuba-congas`. Start with a lowercase letter and use up to 48 lowercase letters, digits, hyphens or underscores.
2. Click **Open VST editor**. On the host desktop, choose the sound, for example **Kontakt 7 → Cuba → Conga Set**. Wait for the samples to finish loading, then close the native window. The DAW captures a private draft. On Windows the editor process uses per-monitor DPI awareness and gives borderless editors a movable title bar.
3. Click a note or enter a MIDI number and velocity and choose **Play**. This restores the draft in another instance so you can check the sound before saving. Use the octave buttons to explore notes 0–127. Optionally name a note and choose **Map note**. To change a label, select it and choose **Update note**. The × removes the mapping. Mappings describe the instrument's pitches and leave the MIDI unchanged.
4. Choose **Save instrument**. The description, alias and note labels are visible to authenticated agents. Keep private information out of these fields. Choose the sound in Studio's **Sound** selector or use `vst:cuba-congas` in the project API. Each track gets its own VST instance. Track parameter changes stay with the track.
5. Select a saved sound to audition it, change its description or mapping, reopen its native state, rename it or delete it. **Discard draft** leaves the saved sound intact. Changing the saved patch affects projects referencing that alias on their next load. Renaming or deleting leaves those projects unchanged, so reassign their tracks. Disabling the base VST also withdraws all its configured sounds until it is enabled again.

During **Open VST editor** and **Reopen VST editor**, the dashboard shows elapsed time and highlights **Host → Plugin → Sound → Editor**. The active step explains what the host is doing, such as restoring a saved sound or preparing audio. Hover over the timer to see time spent in that step. For sample loading inside Kontakt, check its native window. The dashboard has no access to the sampler's internal percentage.

Choose **Reopen VST editor** to keep adjusting the captured sound before saving. The form keeps your alias, description and note mappings. If the plugin fails during a later pass, you can retry or save the last successful capture. The dashboard keeps one editor draft at a time. Save before restarting the host.

To update a shared alias, reopen it from **Saved instruments**. When editing from Studio, the new sound includes the track's control values. If another edit changes the project before you save, the new sound stays in the library. Review the project and select the sound manually to use it.

Back up `instruments.yaml` and `patches/configured/` together. The YAML records the source alias, descriptive metadata and a SHA-256 digest. The private `.vststate` file holds the complete binary state returned by the plugin (up to 128 MiB). The DAW checks the digest when opening it. Keep the same compatible VST, sample libraries and licenses installed. External sample files are not copied. The source's exposed control policy and effects still apply. Existing manual `preset`, `state` and CLI capture workflows continue to work.

#### Instrument checks

Choose **Parallel checks** in the left panel. On narrow screens the panel appears above the library. **Auto** uses 60% of the logical CPUs available to the host process, rounded to the nearest whole number, with a minimum of one and a maximum of 64. For example, an 8-core host runs up to 5 checks and a 16-core host runs up to 10. You can also set a fixed limit of **1–8**. Choose **1** for serial checks or to reduce memory use with large sample libraries. The browser remembers the setting for that dashboard address.

Single additions and batches share one queue. Raising the limit starts waiting checks immediately. Lowering it lets current checks finish. Each check uses a separate temporary process. The render service continues to serialize audio renders.

The panel shows **Working** while checks run and **Idle** when the queue empties. The bar counts completed checks across selections, including failures. **Passed** means a check succeeded and is waiting for its batch to save. **Enabled** means it was saved. Failed entries show the reason and stay disabled. Results remain visible until the next run. Refreshing the page reconnects to checks in the running admin process.

Only the pending instruments, their aliases and their whitelist slots are reserved. Keep searching, exporting, rescanning, editing other instruments or submitting another selection. The dashboard checks for external file changes before saving each batch.

#### Plugin types and descriptions

The **Type** column shows where each classification came from. Manifest data takes priority, followed by a successful instrument check, live editor metadata and the offline catalog.

| Source | How the dashboard identifies the type |
| --- | --- |
| **VST3** | The installed plugin declares an instrument or effect in [Steinberg’s optional `moduleinfo.json` file](https://steinbergmedia.github.io/vst3_dev_portal/pages/Technical%2BDocumentation/VST%2BModule%2BArchitecture/ModuleInfo-JSON.html). A live plugin can also report its type when opened. |
| **Checked** | The installed plugin passed an instrument check and was enabled during this admin session. The label expires when the file changes, the alias is removed or the admin process restarts. |
| **Catalog** | The plugin name matches an offline entry for an instrument, effect, utility, host or shell. This suggestion never grants access or overrides a reported type. |
| **Unverified** | No source identified the type. A plugin can have this label before any check has run. |

Use **All types** to filter by the displayed type. The dashboard and render API share the offline descriptions and developer hints in `admin_ui/plugin_catalog.json`. Icons remain in `admin_ui/plugin_catalog.js`.

#### Exporting the plugin list

Click **Export** and choose **Download CSV** for a spreadsheet or **Download JSON** for scripts. The browser downloads every entry from the latest scan, including effects, unverified plugins and missing installations. Filters and selections do not narrow the export. To include nonstandard Windows installation locations, use **Scan folders → Scan all drives** first.

Each entry includes its name, vendor, version, saved alias, access status, whitelist membership, file presence and local path. The `kind` field preserves the raw scan result. Both formats include `display_kind`, `kind_source`, `description`, `category`, `category_source`, `developer` and `developer_source`. Multiple categories are separated by a vertical bar. Review paths before sharing. Temporary scan IDs and unsaved edits are excluded. CSV prefixes formula-like values with an apostrophe. JSON preserves the original values.

#### Selecting plugins

| Gesture in the list | Action |
| --- | --- |
| Click an available row | Select only that plugin and show its details |
| Ctrl+click or tap on a touchscreen | Toggle one plugin while keeping the other selections |
| Shift+click | Select the range from the previous anchor to the clicked row, in either direction |
| Ctrl+Shift+click | Add a range to your selection |
| Drag across rows | Select a range. Hold Ctrl to add it. Hold near the top or bottom to scroll |
| Right-click | Review the selection, copy the installation path or access other actions |
| Ctrl+A | Select all available results in the current view |
| Esc or click empty list space | Clear the selection |

Use Command in place of Ctrl on macOS. Up and Down move through the list. Hold Shift to extend the range. Filtering keeps your selections but resets the range start if it disappears. Missing files, VST3-declared effects, busy plugins and whitelisted instruments are skipped. Selection alone never loads plugins or changes the whitelist.

### Patches and manual configuration

For manual setup, use `config.example.yaml` as a template for `config.yaml` and `instruments.example.yaml` for `instruments.yaml`. Keep existing files if present. Remove unused example aliases and set exact local `vst3` paths before starting the host. Use `plugin_name` to select one instrument inside a bundle. For Windows bundles the host resolves the matching x64 module inside the configured directory. Relative paths resolve beside `instruments.yaml`.

- For GUI samplers, set `state: 'patches\piano.vststate'` and run `uv run --locked --no-dev python -m daw.plugins.save_patch piano` on the interactive desktop. Choose the sound, wait for samples to load, then close the editor. Use `--overwrite` to edit an existing capture.
- Alternatively, use `preset` for a local `.vstpreset` or omit both for the factory sound. Optional `defaults` override patch parameters. Use `expose` to allow only selected parameter names, or `[]` to disable tweaks. Omission exposes usable controls.
- Keep the config, patches and plugin directories inaccessible to the VM. Use a dedicated non-admin Windows account. For JSON saves, grant it write access to `C:\MIDIAirlock\renders`. Keep that directory local and private.

### Connect an AI agent

Once the renderer is listening, **copy just the full AI invitation URL** from the console into a trusted agent's chat. Include everything after `#`. The agent needs HTTP access to the renderer and the ability to make requests with custom headers.

```text
http://192.168.1.23:8765/ai#token=<one-use-invitation>
```

The link works once within **15 minutes**. The agent reads the instructions at `GET /ai`, exchanges the invitation for an **eight-hour session**, and lists the instruments available on demand. Opening the prompt or previewing the link leaves the invitation available. Restarting the server invalidates all invitations and sessions.

The console and **Copy new AI link** use the same address. On Windows the launcher prefers active physical Ethernet and Wi-Fi adapters, even when a VPN controls the default route. Within that group it prefers an adapter with a gateway, then the lower Windows interface metric. The console lists the selected adapter and alternative addresses. Other platforms use the default route and then try addresses assigned to the host. Without a usable private address, the renderer starts locally and the dashboard explains how to enable remote invitations.

- **Same private network** — Run `.\run-server.bat`. Choose **Server → Check connection → Copy test URL**. Open the test URL on the AI computer. You should see the DAW instructions. This leaves the invitation valid. If the test fails with a VPN connected, check that the VPN permits local network access and the firewall allows the AI computer to reach the render port.
- **Multiple adapters, VPN or VM** — Choose the host adapter the other machine can reach. For example, `.\run-server.bat --host 192.168.1.23` binds the render API to that IP and uses it in invitations. Substitute the DAW computer's address. To reuse this choice, set `DAW_HOST` to the adapter IP. The command-line `--host` option takes precedence. After changing the bind address, restart the launcher and use the new invitation.
- **Private HTTPS tunnel or reverse proxy** — For a gateway on the DAW computer that forwards to `127.0.0.1:8765`, use `.\run-server.bat --host 127.0.0.1 --public-url https://daw.example.net`. Include any external port and path prefix. The gateway must forward all API routes and strip the prefix. You can also set `DAW_PUBLIC_URL`. The command-line option takes precedence.

`--public-url` changes the advertised base URL only. It neither creates a tunnel nor modifies firewall rules. Keep the API off public interfaces. Use a trusted network or an encrypted connection. Direct TLS is available through `--ssl-certfile` and `--ssl-keyfile`. Forward only the render API and keep the private dashboard on the DAW computer.

### Suggestions from your plugin library

An authenticated AI can browse the scanned library, including disabled VSTs. The instructions at `/ai` ask the agent to check for useful alternatives when choosing sounds. For example, if a solo needs sustained, expressive notes and SWAM Cello 3 is installed but disabled, the agent can explain why it would fit and offer a part using an enabled instrument in the meantime. Effects can inform manual mixing suggestions.

To accept a suggestion, search for its name in **Plugin library**, choose **Add to whitelist** and complete the check. Tell the agent when the instrument is enabled. It can refresh the available aliases and use the new one in the same session. Catalog access never authorizes enabling, opening, loading or rendering a disabled plugin.

The agent sees the latest dashboard scan, including **Scan all drives** when you choose it. Before any dashboard scan, the first catalog read discovers the standard folders and `DAW_VST3_DIRS` once. Use **Rescan** after installing plugins. The agent cannot supply a search path or initiate a full-drive scan.

### Operator token and replacement links

If `DAW_API_TOKEN` is unset or empty, the launcher generates a fresh operator token and prints `DAW_API_TOKEN=<token>` once in the console. Keep that line private. The generated token lasts for this server run only.

To reuse a token across restarts, set `DAW_API_TOKEN` before launching. Both scripts reuse an existing value without printing it. Use 32–256 random characters from `A–Z`, `a–z`, `0–9`, `_` and `-`. Invalid values stop startup.

To create another invitation, use **Copy new AI link** or run the following commands in a trusted PowerShell terminal. Set `$base` to the advertised address shown in **Server**. If you use a gateway, set `$listener` to the direct address on the host so the operator token stays on the DAW computer. If the launcher generated the operator token, paste just its value at the hidden prompt. The new link replaces any unused invitation and leaves active sessions running.

```powershell
$base = 'http://192.168.1.23:8765'
$listener = $base
& {
    $token = $env:DAW_API_TOKEN
    if (!$token) {
        $secret = Read-Host 'DAW_API_TOKEN' -AsSecureString
        $token = [System.Net.NetworkCredential]::new('', $secret).Password
    }
    $headers = @{ Authorization = "Bearer $token" }
    $invite = Invoke-RestMethod -Method Post -Uri "$listener/ai/invite" -Headers $headers -MaximumRedirection 0
    $base + $invite.link
}
```

The launcher accepts Uvicorn options such as `--port 8770`. Use `--port 0` to choose an available render port.

## Agent example

For a scripted client, set `DAW_INVITE_URL` to the complete invitation in the guest. Save the snippet as `client.py` beside `take.mid`. Adjust aliases for the host and run `uv run --no-project --with requests client.py`. Reuse the resulting session headers for subsequent renders in that process.

```python
import json
import os
from pathlib import Path

import requests

url, separator, invitation = os.environ.pop("DAW_INVITE_URL").rpartition("/ai#token=")
if not separator or not invitation:
    raise ValueError("Supply the full AI invitation URL")
session = requests.post(
    url + "/session",
    headers={"Authorization": "Bearer " + invitation},
    allow_redirects=False,
    timeout=10,
)
session.raise_for_status()
headers = {"Authorization": "Bearer " + session.json()["access_token"]}
response = requests.get(url + "/limits", headers=headers, allow_redirects=False, timeout=10)
response.raise_for_status()
limits = response.json()
options = {
    "channels": {
        "0": "piano",
        "1": {"instrument_id": "strings", "gain_db": -4.0, "pan": 0.25},
    },
    "tail_seconds": min(2.0, limits["max_tail_seconds"]),
    "response_mode": "wav",
}
with Path("take.mid").open("rb") as midi:
    response = requests.post(
        url + "/render",
        headers=headers,
        files={"midi": ("take.mid", midi, "audio/midi")},
        data={"config": json.dumps(options)},
        allow_redirects=False,
        timeout=(5, limits["render_timeout_seconds"] + 20),
    )
response.raise_for_status()
Path("take.wav").write_bytes(response.content)
print(json.loads(response.headers["X-Audio-Metrics"]))
```

## API

- `GET /ai` is a public plain-text prompt. It contains no credentials, catalog or host settings. The fragment after `#` stays in the original link. The agent reads it there and sends the invitation as `Authorization: Bearer <invitation>` to `POST /session` with an empty body. HTTP 201 returns `access_token`, `token_type` and `expires_in` in seconds.
- `GET /health`, `GET /limits`, `GET /catalog`, `GET /instruments`, `POST /instruments/load` and `POST /render` require `Authorization: Bearer <token>`. Both session and operator tokens work. Only the operator token can call `POST /ai/invite`, which returns a relative `link` and `expires_in` in seconds. The admin dashboard has its own separate credential.
- `GET /limits` reports the current maximum duration, default and maximum tails, processing timeout, MIDI size, event and part limits, sample rate, bit depth and whether JSON saves are enabled. The AI can check these values before rendering. Only the private dashboard can edit settings.
- `GET /catalog?status=disabled&kind=instrument&q=strings` searches installed instruments that could be enabled. Omit the filters for the full library. The optional `q` matches words in names, developers, categories and descriptions. Filter `kind` by `instrument`, `effect`, `utility`, `host` or `unknown`, and `status` by `enabled`, `disabled`, `checking`, `failed` or `missing`.
- Catalog pages include `scope`, `total`, `plugins` and `next_offset`. Use `limit` (default 50, maximum 100) and pass `next_offset` as `offset` until it is null. Entries include plugin metadata, `kind_source`, presence and enablement. Only enabled rows include a usable alias. Paths, raw state, inactive aliases and dashboard action IDs stay on the host.
- `GET /health` distinguishes `available_instruments` from `loaded_instruments`. A healthy idle server can report empty `loaded_instruments`. `GET /instruments` returns each alias with `status`, `loaded` and `parameters`. Both reads leave idle instruments unloaded.
- Configured sounds also have `configured: true`, `source`, `description` and `articulations` on `GET /instruments`, `GET /studio/instruments` and their catalog entries. See [the agent guide](docs/agent-audio.md#configured-instruments) for a working example.
- Authenticated `POST /instruments/audition` accepts `{"alias":"cuba-congas","note":62,"velocity":96,"channel":0,"duration_ms":400}` and returns stereo WAV with `X-Audio-Metrics`. Use any enabled alias and a MIDI note (0–127). Other fields are optional, with the defaults shown. Velocity is 1–127, channel is 0–15 and note duration is 30–3000 ms. Normal renderer limits and the default release tail apply.
- To inspect parameters before rendering, send `POST /instruments/load` with JSON `{"aliases":["piano"]}`. It returns the requested entries with their parameter maps. Check units, bounds, steps and enum choices before sending overrides. Use this only when needed. A regular render loads its instruments automatically.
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

A single HTTP worker coordinates isolated native processes. Each process owns its plugins and performs initialization, resets, state restoration and synthesis on its main thread. The mixer combines unquantized stereo routes in order before applying master processing and encoding one WAV. Renders remain serialized. Unchanged instruments stay warm across whitelist edits. Removing an alias releases its slot and changing the sample rate invalidates all warm slots. The first render includes any required loads in its timeout budget. [Pedalboard can internally recreate a native instrument](https://github.com/spotify/pedalboard/blob/v0.9.26/pedalboard/ExternalPlugin.h#L1094-L1106) during `reset()`, so sample reload cost depends on the plugin. The process isolates crashes but has the Windows account's privileges. Trust only locally vetted plugins and patches.

Retry `429` after `Retry-After`. Correct size (`413`) or MIDI/options (`422`) errors before retrying. Check host logs for failed aliases (`503`) or storage (`507`). After a native crash or timeout (`504`), inspect the failed instrument in **Server**. Retry after resolving any plugin or license issue. Restart after replacing a patch or plugin file at the same path. While either file is invalid, the running render API returns `503` until it is corrected. A missing settings file uses the defaults. A missing instrument file leaves the library empty.

## Development

Python code lives under `daw/`. The `api` package owns the renderer and local admin endpoints, `host` starts both listeners and tracks their status, `config` manages settings and migration, `plugins` manages VST3 discovery and approvals, and `render` handles MIDI, mixing and worker processes. The `studio` package owns project storage, editing, sequencing, media and mixdown. Its browser editor lives in `admin_ui/studio/`. The `realtime` package runs a separate process for live VSTs, sample scheduling, mixing and device output. The private dashboard WebSocket carries controls, meters and optional stereo PCM to a browser AudioWorklet. The root shell and batch launchers invoke `daw.host.launcher`.

Live sessions with multiple new VSTs use dedicated processes. Each instance stays on its owning process's main thread through playback and teardown. The mixer sends one batch of MIDI events per process per block, collects stereo samples for each track and mixes in project order. A single load runs directly in the mixer.

To benchmark live processing without opening an audio device, use the built-in *Afterglow* arrangement. The second example replaces the first two tracks with enabled VST aliases. Substitute aliases from your own library. Compare **Start(s)** with different **Parallel loads** values to measure process and instrument startup. Block timings include communication with the VST processes and exclude device and network delays.

```powershell
uv run --locked python -m daw.realtime.benchmark --rate 48000
uv run --locked python -m daw.realtime.benchmark --alias piano --alias bass --frames 256 --seconds 20
```

```powershell
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m unittest discover -s tests -v
```

The default sync includes the `dev` group. Set `MDA_VST3` to the built Steinberg `mda-vst3.vst3` bundle to run the native tests. Windows CI builds the bundle in the runner workspace.

Run the optional browser tests against a synthetic plugin catalog with the following commands. If Chromium is already installed, set `CHROMIUM` to its executable path and skip the install command.

```powershell
uv run --locked --with playwright==1.62.0 playwright install chromium --only-shell
uv run --locked --with playwright==1.62.0 python -m unittest tests.browser_selection tests.browser_studio tests.browser_presets -v
```

Run `node --test tests/plugin_catalog.test.js` to check the offline descriptions, icon data and fallback behavior. The dashboard itself does not require Node.

Manage dependencies in `pyproject.toml` with `uv add` or `uv add --dev`. Commit `uv.lock` with any dependency changes. Regenerate the compatibility export with `uv export --locked --no-dev --no-emit-project --no-annotate --output-file requirements.txt`. CI checks that the export matches the lockfile.
