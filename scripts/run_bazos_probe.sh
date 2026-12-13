#!/usr/bin/env bash
# ---------------------------------------------------------------
# Bazoš submission probe using PhoneBroker API and ADB.
# Saves UI dumps, screenshots and button attributes required by ClientA.
# ---------------------------------------------------------------
set -euo pipefail

# Use the shared ADB wrapper (nftables-safe: runs as the phonebroker uid)
source "$(cd "$(dirname "$0")" && pwd)/adb_cmd.sh"

# ==== CONFIGURATION =================================================
BASE_URL="http://127.0.0.1:$(python3 -c "import yaml; print(yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['port'])" 2>/dev/null || python3 -c "import yaml; print(yaml.safe_load(open('config/broker.yaml'))['port'])")"
DEVICE_SERIAL="YOUR_ADB_SERIAL"
REPORT_DIR="$(pwd)/.a/reports/bazos_probe"
mkdir -p "$REPORT_DIR"

# Helper wrapper for adb with specific device (via adb_cmd)
adb_s() { adb_cmd -s "$DEVICE_SERIAL" "$@"; }

# ==== 1. CREATE LEASE ===============================================
# Note: priority=interactive, operation=client_a-bridge
LEASE_RESP=$(curl -s -X POST "$BASE_URL/lease" \
    -H "Content-Type: application/json" \
    -d '{"project":"PhoneBroker","platform":"bazos_cz","priority":"interactive","operation":"client_a-bridge","max_duration_s":600}')
LEASE_ID=$(echo "$LEASE_RESP" | jq -r .lease_id)
if [[ -z "$LEASE_ID" || "$LEASE_ID" == "null" ]]; then
  echo "Failed to create lease: $LEASE_RESP" >&2
  exit 1
fi
echo "Lease ID: $LEASE_ID" > "$REPORT_DIR/lease_info.txt"

# ==== 2. PREPARE TWO JPGs ===========================================
convert -size 80x80 xc:red "$REPORT_DIR/img1.jpg"
convert -size 80x80 xc:blue "$REPORT_DIR/img2.jpg"

# ==== 3. PUSH MEDIA ==================================================
push_resp=$(curl -s -X POST "$BASE_URL/lease/${LEASE_ID}/ops/push_media" \
    -F "files=@$REPORT_DIR/img1.jpg" -F "files=@$REPORT_DIR/img2.jpg")
 echo "$push_resp" > "$REPORT_DIR/push_media.json"

# ==== 4. VERIFY FILES ON DEVICE ======================================
adb_s shell ls "/sdcard/Pictures/phonebroker/${LEASE_ID}" > "$REPORT_DIR/device_files.txt"

# ==== 5. LAUNCH BAZOS APP ===========================================
adb_s shell monkey -p cz.ackee.bazos -c android.intent.category.LAUNCHER 1
sleep 5

# ==== 6. DISMISS PERMISSION DIALOGS ===============================
for btn in "permission_deny_and_dont_ask_again_button" "permission_deny_button"; do
  if adb_s exec-out uiautomator dump /dev/stdout | grep -q "$btn"; then
    BOUNDS=$(adb_s exec-out uiautomator dump /dev/stdout |
      grep -o "resource-id=\"$btn\".*bounds=\"[^\"]*\"" |
      grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
    if [[ -n "$BOUNDS" ]]; then
      X=$(echo "$BOUNDS" | cut -d',' -f1 | tr -d '[')
      Y=$(echo "$BOUNDS" | cut -d',' -f2 | cut -d']' -f1)
      adb_s shell input tap "$X" "$Y"
    fi
  fi
done

# ==== 7. NAVIGATE TO "NEW AD" ======================================
NAV_BOUNDS=$(adb_s exec-out uiautomator dump /dev/stdout |
  grep -o "resource-id=\"[^\"]*bottom_nav_new_ad[^\"]*\".*bounds=\"[^\"]*\"" |
  head -n1 | grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
if [[ -n "$NAV_BOUNDS" ]]; then
  X=$(echo "$NAV_BOUNDS" | cut -d',' -f1 | tr -d '[')
  Y=$(echo "$NAV_BOUNDS" | cut -d',' -f2 | cut -d']' -f1)
  adb_s shell input tap "$X" "$Y"
fi
sleep 3

# ==== 8. SKIP TUTORIAL CAROUSEL ====================================
for txt in "CONTINUE" "UNDERSTOOD"; do
  BOUNDS=$(adb_s exec-out uiautomator dump /dev/stdout |
    grep -o "text=\"$txt\".*bounds=\"[^\"]*\"" |
    head -n1 | grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
  if [[ -n "$BOUNDS" ]]; then
    X=$(echo "$BOUNDS" | cut -d',' -f1 | tr -d '[')
    Y=$(echo "$BOUNDS" | cut -d',' -f2 | cut -d']' -f1)
    adb_s shell input tap "$X" "$Y"
    sleep 1
  fi
done

# ==== 9. FILL PUBLIC FIELDS (title, description, price) ==========
# Title (first EditText)
TITLE_BOUNDS=$(adb_s exec-out uiautomator dump /dev/stdout |
  grep -m1 -o "class=\"android.widget.EditText\".*bounds=\"[^\"]*\"" |
  grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
if [[ -n "$TITLE_BOUNDS" ]]; then
  X=$(echo "$TITLE_BOUNDS" | cut -d',' -f1 | tr -d '[')
  Y=$(echo "$TITLE_BOUNDS" | cut -d',' -f2 | cut -d']' -f1)
  adb_s shell input tap "$X" "$Y"
  sleep 1
  adb_s shell input text "PROBE%20PHONEBROKER%20DELETE"
fi
# Description – move focus (KEYCODE_TAB)
adb_s shell input keyevent 61
sleep 1
adb_s shell input text "UI%20probe.%20Not%20a%20real%20offer.%20Please%20ignore."
# Price – next field
adb_s shell input keyevent 61
sleep 1
adb_s shell input text "1"

# ==== 10. OPEN GALLERY ==============================================
ADD_PHOTOS_BOUNDS=$(adb_s exec-out uiautomator dump /dev/stdout |
  grep -o "text=\"Add photos\".*bounds=\"[^\"]*\"" | head -n1 |
  grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
if [[ -n "$ADD_PHOTOS_BOUNDS" ]]; then
  X=$(echo "$ADD_PHOTOS_BOUNDS" | cut -d',' -f1 | tr -d '[')
  Y=$(echo "$ADD_PHOTOS_BOUNDS" | cut -d',' -f2 | cut -d']' -f1)
  adb_s shell input tap "$X" "$Y"
fi
sleep 2
# Choose from gallery
GALLERY_BOUNDS=$(adb_s exec-out uiautomator dump /dev/stdout |
  grep -o "text=\"Choose from gallery\".*bounds=\"[^\"]*\"" | head -n1 |
  grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
if [[ -n "$GALLERY_BOUNDS" ]]; then
  X=$(echo "$GALLERY_BOUNDS" | cut -d',' -f1 | tr -d '[')
  Y=$(echo "$GALLERY_BOUNDS" | cut -d',' -f2 | cut -d']' -f1)
  adb_s shell input tap "$X" "$Y"
fi
sleep 3

# ==== 11. CAPTURE UI BEFORE SELECTING NEW PHOTOS ====================
adb_s exec-out uiautomator dump /dev/stdout > "$REPORT_DIR/ui_before_gallery.txt"
adb_s exec-out screencap -p /sdcard/before.png
adb_s exec-out pull /sdcard/before.png "$REPORT_DIR/before_gallery.png"
# Existing photo descriptors
grep -o "content-desc=\"Photo taken on[^\"]*\"" "$REPORT_DIR/ui_before_gallery.txt" > "$REPORT_DIR/existing_photos.txt"

# ==== 12. WAIT FOR NEW PHOTOS APPEAR ===============================
sleep 2
adb_s exec-out uiautomator dump /dev/stdout > "$REPORT_DIR/ui_after_gallery.txt"
# All descriptors now
grep -o "content-desc=\"Photo taken on[^\"]*\"" "$REPORT_DIR/ui_after_gallery.txt" > "$REPORT_DIR/all_photos.txt"
# New ones (diff)
new_photos=$(comm -13 <(sort "$REPORT_DIR/existing_photos.txt") <(sort "$REPORT_DIR/all_photos.txt") | cut -d'=' -f2 | tr -d '"')

# ==== 13. SELECT NEW PHOTOS ========================================
while IFS= read -r desc; do
  # Find line containing this descriptor in after dump
  line=$(grep -n "content-desc=\"$desc\"" "$REPORT_DIR/ui_after_gallery.txt" | head -n1 | cut -d: -f1)
  if [[ -z "$line" ]]; then continue; fi
  # Extract bounds from same line (or the next few chars)
  bounds=$(sed -n "${line}s/.*bounds=\"\([^\"]*\)\".*/\1/p" "$REPORT_DIR/ui_after_gallery.txt")
  if [[ -n "$bounds" ]]; then
    X=$(echo "$bounds" | cut -d',' -f1 | tr -d '[')
    Y=$(echo "$bounds" | cut -d',' -f2 | cut -d']' -f1)
    adb_s shell input tap "$X" "$Y"
    sleep 0.5
  fi
done <<< "$new_photos"

# ==== 14. CAPTURE UI AFTER SELECTION (before confirm) ===============
adb_s exec-out uiautomator dump /dev/stdout > "$REPORT_DIR/ui_selected.txt"
adb_s exec-out screencap -p /sdcard/selected.png
adb_s exec-out pull /sdcard/selected.png "$REPORT_DIR/selected_gallery.png"

# ==== 15. FIND CONFIRM BUTTON =======================================
confirm_line=$(adb_s exec-out uiautomator dump /dev/stdout |
  grep -E "text=\"(Add \(2\)|Done|DONE)\"" | head -n1)
if [[ -n "$confirm_line" ]]; then
  echo "$confirm_line" > "$REPORT_DIR/confirm_raw.txt"
  btn_text=$(echo "$confirm_line" | grep -o "text=\"[^\"]*\"" | cut -d'"' -f2)
  btn_res_id=$(echo "$confirm_line" | grep -o "resource-id=\"[^\"]*\"" | cut -d'"' -f2 || echo "null")
  btn_cd=$(echo "$confirm_line" | grep -o "content-desc=\"[^\"]*\"" | cut -d'"' -f2 || echo "null")
  btn_clickable=$(echo "$confirm_line" | grep -o "clickable=\"[^\"]*\"" | cut -d'"' -f2 || echo "null")
  btn_bounds=$(echo "$confirm_line" | grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
  printf "text=%s\nresource-id=%s\ncontent-desc=%s\nclickable=%s\nbounds=%s\n" \
    "$btn_text" "$btn_res_id" "$btn_cd" "$btn_clickable" "$btn_bounds" > "$REPORT_DIR/confirm_button.txt"
  # Tap centre of bounds
  X=$(echo "$btn_bounds" | cut -d',' -f1 | tr -d '[')
  Y=$(echo "$btn_bounds" | cut -d',' -f2 | cut -d']' -f1)
  adb_s shell input tap "$X" "$Y"
fi
sleep 3

# ==== 16. CAPTURE UI AFTER CONFIRM (should be back to form) ========
adb_s exec-out uiautomator dump /dev/stdout > "$REPORT_DIR/ui_after_confirm.txt"

# ==== 17. PRESS ADD AD ONCE =========================================
ADD_AD_BOUNDS=$(adb_s exec-out uiautomator dump /dev/stdout |
  grep -o "text=\"Add\".*bounds=\"[^\"]*\"" | head -n1 |
  grep -o "bounds=\"[^\"]*\"" | cut -d'"' -f2)
if [[ -n "$ADD_AD_BOUNDS" ]]; then
  X=$(echo "$ADD_AD_BOUNDS" | cut -d',' -f1 | tr -d '[')
  Y=$(echo "$ADD_AD_BOUNDS" | cut -d',' -f2 | cut -d']' -f1)
  adb_s shell input tap "$X" "$Y"
  echo "ADD AD tapped" > "$REPORT_DIR/add_ad.txt"
else
  echo "ADD AD button not found" > "$REPORT_DIR/add_ad.txt"
fi
sleep 1

# ==== 18. FINAL SCREENSHOTS (immediate & after UI stabilises) ======
adb_s exec-out screencap -p /sdcard/final1.png
adb_s exec-out pull /sdcard/final1.png "$REPORT_DIR/final_1.png"
# Poll for stable UI (max 15s)
prev=""
for i in {1..5}; do
  sleep 3
  adb_s exec-out uiautomator dump /dev/stdout > "$REPORT_DIR/ui_final_${i}.txt"
  cur=$(cat "$REPORT_DIR/ui_final_${i}.txt")
  if [[ "$prev" == "$cur" ]]; then break; fi
  prev="$cur"
done
adb_s exec-out screencap -p /sdcard/final2.png
adb_s exec-out pull /sdcard/final2.png "$REPORT_DIR/final_2.png"

# ==== 19. LIST VISIBLE TEXTS (exclude phone/index placeholders) =====
last_ui=$(ls $REPORT_DIR/ui_final_*.txt | tail -n1)
grep -o "text=\"[^\"]*\"" "$last_ui" | cut -d'"' -f2 > "$REPORT_DIR/visible_texts.txt"
sed -i "/‹телефон›/d; /‹индекс›/d" "$REPORT_DIR/visible_texts.txt"

# ==== 20. SUMMARY ====================================================
echo "=== Bazoš probe completed ===" > "$REPORT_DIR/summary.txt"
cat "$REPORT_DIR/lease_info.txt" >> "$REPORT_DIR/summary.txt"
cat "$REPORT_DIR/confirm_button.txt" >> "$REPORT_DIR/summary.txt"
cat "$REPORT_DIR/add_ad.txt" >> "$REPORT_DIR/summary.txt"
cat "$REPORT_DIR/visible_texts.txt" >> "$REPORT_DIR/summary.txt"

echo "Report directory: $REPORT_DIR"
