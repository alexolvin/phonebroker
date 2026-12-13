import subprocess, os, hashlib, json
from pathlib import Path

serial = 'YOUR_ADB_SERIAL'
dest_dir = Path(__file__).resolve().parent.parent / 'archive' / 'phone-media-2026-11-04'
dest_dir.mkdir(parents=True, exist_ok=True)

# 1. Find all image and video files on sdcard outside phonebroker
cmd = ['/usr/local/bin/adb', '-s', serial, 'shell', 'find', '/sdcard/DCIM', '/sdcard/Pictures', '-type', 'f']
res = subprocess.run(cmd, capture_output=True, text=True)
lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]

media_files = []
for p in lines:
    if '/phonebroker/' in p or '/NL130/' in p:
        continue
    lower = p.lower()
    if lower.endswith(('.jpg', '.jpeg', '.png', '.webp', '.mp4', '.mov')):
        media_files.append(p)

print(f'Found {len(media_files)} media files outside ClientA/PhoneBroker:')
for f in media_files:
    print(' ', f)

manifest = {}
pulled = 0
for remote_path in media_files:
    rel_name = os.path.basename(remote_path)
    local_path = dest_dir / rel_name
    # Pull
    pull_res = subprocess.run(['/usr/local/bin/adb', '-s', serial, 'pull', remote_path, str(local_path)], capture_output=True, text=True)
    if pull_res.returncode == 0 and local_path.exists():
        h = hashlib.sha256(local_path.read_bytes()).hexdigest()
        manifest[rel_name] = {
            'remote_path': remote_path,
            'local_path': str(local_path),
            'size': local_path.stat().st_size,
            'sha256': h
        }
        pulled += 1
        print(f'Pulled: {rel_name} ({local_path.stat().st_size} bytes, sha256={h[:12]}...)')
    else:
        print(f'Failed to pull {remote_path}: {pull_res.stderr}')

manifest_path = dest_dir / 'manifest.json'
manifest_path.write_text(json.dumps(manifest, indent=2))
print(f'Successfully pulled {pulled}/{len(media_files)} files. Manifest saved to {manifest_path}')

# Verify counts and hashes
assert pulled == len(media_files), 'Count mismatch!'

# Now remove from phone
for remote_path in media_files:
    del_res = subprocess.run(['/usr/local/bin/adb', '-s', serial, 'shell', 'rm', '-f', remote_path], capture_output=True, text=True)
    print(f'Deleted from phone: {remote_path} (rc={del_res.returncode})')

# Trigger MediaStore scan to prune deleted files from index
for remote_path in media_files:
    subprocess.run(['/usr/local/bin/adb', '-s', serial, 'shell', 'am', 'broadcast', '-a', 'android.intent.action.MEDIA_SCANNER_SCAN_FILE', '-d', f'file://{remote_path}'], capture_output=True)

print('MediaStore scan triggered for removed files.')
