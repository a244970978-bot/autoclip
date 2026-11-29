#!/usr/bin/env python3
"""Start/stop the prepared macOS local caption workspace. Never installs/downloads."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import shlex
import socket
import subprocess
import stat
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
PINS = json.loads((ROOT / 'backend/assets/local_captions/runtime-pins.json').read_text())
FF = PINS['ffmpeg']


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def owned(pid, data):
    p = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'command='], capture_output=True, text=True)
    return 'backend.local_captions_app' in p.stdout and '--data-dir ' + str(data) + ' ' in p.stdout


def valid_port(port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError('Invalid local workspace port')
    return port


def registered_folder(root, rel):
    private = root / '.local'
    if (not isinstance(rel,str) or not rel or len(rel)>1024 or Path(rel).is_absolute()
            or any(n in ('', '.', '..') or any(ord(c)<32 or c in ':\\' for c in n)
                   for n in rel.split('/'))):
        raise ValueError('Invalid local workspace selection')
    target = private / rel
    for folder in (private, *(private.joinpath(*rel.split('/')[:i+1]) for i in range(len(rel.split('/')))),
                   target/'projects',target/'runtime'):
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError('Selected local workspace is missing or changed; select it again explicitly')
    st = target.stat()
    return target, [st.st_dev, st.st_ino]


def select_workspace(root, data, port):
    # Persist a local directory choice, not a URL, video id, caption, model or process identity.
    valid_port(port)
    private = root / '.local'
    rel = Path(os.path.abspath(data)).relative_to(private).as_posix()
    _, ident = registered_folder(root, rel)
    target = private / 'main-workbench.json'
    with tempfile.NamedTemporaryFile('w',dir=private,delete=False) as f:
        json.dump(dict(version=1,directory=rel,port=port,identity=ident),f)
        temp = Path(f.name)
    try:
        os.replace(temp,target)
    finally:
        temp.unlink(missing_ok=True)


def workspace_target(root, data, port):
    private = root / '.local'
    if private.is_symlink():
        raise ValueError('Private runtime root may not be a symlink')
    if data is not None:  # An explicit test or historical workspace never changes the shortcut.
        path = Path(data).resolve()
        if path==private or private not in path.parents:
            raise ValueError('Private runtime data must remain under the project .local directory')
        return path, valid_port(19784 if port is None else port)
    rec = private/'main-workbench.json'
    try:
        if rec.is_symlink():
            raise ValueError('Unsafe local workspace selection')
        fd=os.open(rec,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
    except FileNotFoundError:
        return private/'caption-workspace', valid_port(19784 if port is None else port)
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size>4096:
            raise ValueError('Invalid local workspace selection')
        r=json.loads(f.read(4097))
    if (not isinstance(r,dict) or set(r)!={'version','directory','port','identity'} or type(r['version']) is not int
            or r['version']!=1 or not isinstance(r['identity'],list) or len(r['identity'])!=2 or
            not all(type(n) is int for n in r['identity'])):
        raise ValueError('Invalid local workspace selection')
    selected, identity=registered_folder(root,r['directory'])
    if identity!=r['identity']:
        raise ValueError('Selected workspace was moved or replaced; select it again explicitly')
    return selected, valid_port(r['port'] if port is None else port)


def listener_matches(pid, port):
    # A recorded URL (even on loopback) does not prove it belongs to this owned process.
    if type(pid) is not int or pid<=1:return False
    p=subprocess.run(['/usr/sbin/lsof','-nP','-a','-p',str(pid),'-iTCP','-sTCP:LISTEN','-Fn'],
                     capture_output=True,text=True)
    return p.returncode==0 and {v[1:] for v in p.stdout.splitlines() if v.startswith('n')}=={f'127.0.0.1:{port}'}


def running_url(state, port):
    url=f'http://127.0.0.1:{valid_port(port)}'
    if state.get('url')!=url or not listener_matches(state.get('pid'),port):
        raise RuntimeError('The selected local workspace listener cannot be verified; no page was opened')
    return url


def link_optional_small(root, data):
    # Only a verified existing local ASR cache is linked. Missing weights fail inside the UI.
    model = root / '.local/downloads/whisper'
    if (model / 'model.bin').is_file():
        if not all((model / name).is_file() and sha(model / name) == expected for name, expected in PINS['whisper_files'].items()):
            return False
        snapshot = data / 'whisper-models/hub/models--Systran--faster-whisper-small/snapshots/536b0662742c02347bc0e980a01041f333bce120'
        snapshot.mkdir(parents=True, exist_ok=True)
        for name in ['model.bin', 'config.json', 'tokenizer.json', 'vocabulary.txt']:
            if not (model / name).is_file():
                return False
            link = snapshot / name
            if not link.exists():
                link.symlink_to(model / name)
            if link.resolve() != (model / name).resolve():
                return False
        refs = snapshot.parent.parent / 'refs'
        refs.mkdir(exist_ok=True)
        (refs / 'main').write_text(snapshot.name)
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'stop', 'status','select'])
    parser.add_argument('--data-dir',type=Path)
    parser.add_argument('--port',type=int)
    args = parser.parse_args()
    try:
        if args.action=='select':
            if args.data_dir is None or args.port is None:
                parser.error('Pass an existing local workspace and its explicit port')
            select_workspace(ROOT,args.data_dir,args.port)
            print('Local AutoClip workspace selected. No media copied or service started.')
            return 0
        data,port=workspace_target(ROOT,args.data_dir,args.port)
    except (ValueError,OSError) as error:
        parser.error(str(error))
    # Hold the workspace start/stop lock across the listener check and broker creation.
    # Repeated double-clicks join the same actual workspace instead of racing for its port.
    if sys.platform!='darwin':
        parser.error('This launcher has only been implemented for macOS sandbox-exec')
    import fcntl
    runtime=data/'runtime'
    if runtime.is_symlink():parser.error('Invalid local runtime directory')
    runtime.mkdir(parents=True,exist_ok=True)
    with os.fdopen(os.open(runtime/'controller.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600),'ab') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        return run_workspace(args.action,data,port)


def run_workspace(action, data, port):
    runtime = data / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    statefile = runtime / 'server.json'
    state = json.loads(statefile.read_text()) if statefile.exists() else {}
    alive = bool(state.get('pid') and owned(state['pid'], data))
    if action == 'status':
        print(json.dumps({'status': 'running' if alive else 'stopped', 'url': running_url(state,port) if alive else None}))
        return 0
    if action == 'stop':
        if alive:
            os.kill(state['pid'], signal.SIGTERM)
            for _ in range(200):
                if not owned(state['pid'], data):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError('Owned workspace did not stop; no unrelated process was killed')
        for broker in filter(None, (state.get('broker_pid'), state.get('analysis_pid'))):
            command = subprocess.run(['/bin/ps', '-p', str(broker), '-o', 'command='], capture_output=True, text=True).stdout
            if 'backend.local_captions_broker' in command and '--data-dir ' + str(data) + ' ' in command:
                try:
                    os.kill(broker, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        directory = state.get('socket_directory')
        if directory and Path(directory).parent == Path('/private/tmp') and Path(directory).name.startswith('ac-model-'):
            try:
                Path(directory).rmdir()
            except OSError:
                pass  # Don't remove live sockets/credentials or unrelated files.
        statefile.write_text(json.dumps({**state, 'status': 'stopped'}) + '\n')
        print('stopped')
        return 0
    if alive:
        print(running_url(state,port))
        return 0
    probe = socket.socket()
    try:
        # Match the HTTP listener: old loopback connections in TIME_WAIT
        # must not block an immediate controlled restart after a code change.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(('127.0.0.1', port))
        probe.listen(1)  # Still reject a live listener; do not use SO_REUSEPORT.
    finally:
        probe.close()
    python = ROOT / '.local/environments/autoclip-b-2026-11-25/bin/python'
    if not python.is_file():
        raise RuntimeError('Prepared Python environment missing; no installation was attempted')
    binaries = ROOT / '.local/prepared/ffmpeg-9.0.2'
    for name, expected in FF.items():
        if not (binaries / name).is_file() or sha(binaries / name) != expected:
            raise RuntimeError('Approved FFmpeg missing/changed; no download was attempted')
    # Parent-side metadata probes may read files/pipes, never HTTP (including a local proxy).
    probe_wrapper = runtime / 'ffprobe-files-only'
    probe_wrapper.write_text('#!/bin/sh\nexec ' + shlex.quote(str(binaries / 'ffprobe'))
                             + ' -protocol_whitelist file,pipe "$@"\n')
    probe_wrapper.chmod(0o755)
    # Project reads only, home/keychain denied; only the browser-facing parent gets loopback.
    home = Path.home()
    q = lambda p: json.dumps(str(p), ensure_ascii=False)
    base = '(version 1)\n(allow default)\n(deny network*)\n'
    base += '(deny file-read* file-write* (subpath ' + q(home) + '))\n'
    base += '(allow file-read* file-write* (subpath ' + q(ROOT) + '))\n'
    base += '(deny file-read* file-write* (subpath "/Library/Keychains"))\n'
    base += '(deny mach-lookup (global-name "com.apple.securityd") (global-name "com.apple.securityd.xpc"))\n'
    worker_profile, parent_profile = runtime / 'worker.sb', runtime / 'server.sb'
    worker_profile.write_text(base)
    parent_profile.write_text(base + '(allow network-bind (local ip "localhost:*"))\n'
                              '(allow network-inbound (local ip "localhost:*"))\n'
                              '(allow network-outbound (remote ip "localhost:*"))\n')
    isolated_home = runtime / 'home'
    isolated_home.mkdir(exist_ok=True)
    (data / 'tmp').mkdir(exist_ok=True)
    # Legacy, explicitly chosen small checks remain optional; an unavailable small
    # model cannot block the integrated V3 entry or trigger a fallback.
    try:
        link_optional_small(ROOT,data)
    except OSError:
        pass
    env = {'PATH': '/usr/bin:/bin:/usr/sbin', 'HOME': str(isolated_home), 'TMPDIR': str(data / 'tmp'),
           'AUTOCLIP_DATA_DIR': str(data), 'AUTOCLIP_APP_DIR': str(data), 'APP_DIR': str(data),
           'LOG_FILE': str(runtime / 'application.log'), 'AUTOCLIP_FFMPEG_PATH': str(binaries / 'ffmpeg'),
           'AUTOCLIP_FFPROBE_PATH': str(probe_wrapper), 'AUTOCLIP_VIDEO_ENCODER': 'x264',
           'HF_HUB_OFFLINE': '1', 'HF_HUB_DISABLE_TELEMETRY': '1', 'HF_HUB_DISABLE_IMPLICIT_TOKEN': '1',
           'PYTHONDONTWRITEBYTECODE': '1', 'REDIS_URL': 'redis://127.0.0.1:1/0'}
    cmd = ['/usr/bin/sandbox-exec', '-f', str(parent_profile), str(python), '-B', '-m',
           'backend.local_captions_app', '--data-dir', str(data), '--worker-profile', str(worker_profile),
           '--port', str(port)]
    with (runtime / 'server.stdout').open('ab') as out, (runtime / 'server.stderr').open('ab') as err:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=out, stderr=err, start_new_session=True)
    for _ in range(100):
        if proc.poll() is not None:
            raise RuntimeError('Workspace startup failed; inspect private runtime logs')
        sock = socket.socket(); sock.settimeout(.1)
        try:
            sock.connect(('127.0.0.1', port))
            break
        except OSError:
            time.sleep(.1)
        finally:
            sock.close()
    else:
        os.killpg(proc.pid, signal.SIGTERM)
        raise RuntimeError('Workspace did not become ready')
    broker_cmd = ['/usr/bin/sandbox-exec', '-f', str(worker_profile), str(python), '-B', '-m',
                  'backend.local_captions_broker', '--data-dir', str(data), '--server-pid', str(proc.pid)]
    with (runtime / 'broker.stdout').open('ab') as out, (runtime / 'broker.stderr').open('ab') as err:
        broker = subprocess.Popen(broker_cmd, cwd=ROOT, env=env, stdout=out, stderr=err, start_new_session=True)
    time.sleep(.2)
    if broker.poll() is not None:
        os.kill(proc.pid, signal.SIGTERM)
        raise RuntimeError('Offline broker failed to start')
    socket_dir = Path(tempfile.mkdtemp(prefix='ac-model-', dir='/private/tmp'))
    channel = socket_dir / 'model.sock'
    ai_profile = runtime / 'analysis.sb'
    ai_profile.write_text(base + f'(allow network-bind network-inbound (local unix-socket (literal {q(channel)})))\n'
                          f'(allow network-outbound (remote unix-socket (literal {q(channel)})))\n')
    ai_env = {**env, 'AUTOCLIP_MODEL_SOCKET': str(channel),
              'AUTOCLIP_LLAMA_SERVER': str(ROOT / '.local/prepared/ollama-0.40.18/llama-server'),
              'AUTOCLIP_QWEN_MODEL': str(ROOT / '.local/downloads/qwen/Qwen3-8B-Q4_K_M.gguf')}
    with (runtime / 'analysis-broker.log').open('ab') as log:
        analysis = subprocess.Popen([*broker_cmd[:2], str(ai_profile), *broker_cmd[3:], '--analysis'],
                                    cwd=ROOT, env=ai_env, stdout=log, stderr=log, start_new_session=True)
    state = {'pid': proc.pid, 'broker_pid': broker.pid, 'analysis_pid': analysis.pid,
             'socket_directory': str(socket_dir), 'url': f'http://127.0.0.1:{port}', 'status': 'running'}
    statefile.write_text(json.dumps(state) + '\n')
    print(running_url(state,port))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
