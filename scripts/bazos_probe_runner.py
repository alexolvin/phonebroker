#!/usr/bin/env python3
"""
Full interactive probe runner for Bazos submit screen on PhoneBroker.
Executes operations via PhoneBroker HTTP API only.
"""

import sys
import os
import time
import json
import re
import base64
import threading
import urllib.request
import urllib.error
from xml.etree import ElementTree

import yaml
_API_PORT = yaml.safe_load(open('/etc/phonebroker/broker.yaml'))['port'] if os.path.isfile('/etc/phonebroker/broker.yaml') else yaml.safe_load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config', 'broker.yaml')))['port']
API_BASE = f"http://127.0.0.1:{_API_PORT}"
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# ClientA's .env lives in the sibling project; override with CLIENT_A_ENV.
ENV_PATH = os.environ.get("CLIENT_A_ENV") or os.path.join(
    os.path.dirname(_REPO_ROOT), "ClientA", ".env"
)
REPORT_DIR = os.path.join(_REPO_ROOT, ".a", "reports", "bazos_probe")
os.makedirs(REPORT_DIR, exist_ok=True)

def get_token():
    with open(ENV_PATH, "r") as f:
        for line in f:
            if line.startswith("PHONEBROKER_TOKEN_CLIENT_A="):
                return line.strip().split("=", 1)[1]
    raise RuntimeError("PHONEBROKER_TOKEN_CLIENT_A not found")

TOKEN = get_token()

class BrokerClient:
    def __init__(self, base_url, token):
        self.base_url = base_url
        self.token = token
        self.lease_id = None
        self._stop_heartbeat = threading.Event()
        self._heartbeat_thread = None

    def _req(self, path, method="GET", data=None, headers=None, content_type="application/json"):
        url = f"{self.base_url}{path}"
        req_headers = {"Authorization": f"Bearer {self.token}"}
        if headers:
            req_headers.update(headers)
        
        body = None
        if data is not None:
            if content_type == "application/json":
                req_headers["Content-Type"] = "application/json"
                body = json.dumps(data).encode("utf-8")
            else:
                body = data

        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                res_body = resp.read()
                if resp.headers.get_content_type() == "application/json":
                    return json.loads(res_body.decode("utf-8"))
                return res_body
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8")
            print(f"HTTP Error {e.code} on {method} {path}: {err_body}")
            raise

    def start_lease(self):
        payload = {
            "platform": "bazos_cz",
            "priority": "interactive",
            "operation": "client_a-bridge",
            "max_duration_s": 600
        }
        res = self._req("/lease", method="POST", data=payload)
        self.lease_id = res.get("id")
        print(f"[Lease] Acquired: {self.lease_id}, status: {res.get('status')}")
        
        self._stop_heartbeat.clear()
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._heartbeat_thread.start()
        return self.lease_id

    def _heartbeat_loop(self):
        while not self._stop_heartbeat.is_set():
            time.sleep(15)
            if self.lease_id:
                try:
                    self._req(f"/lease/{self.lease_id}/heartbeat", method="POST", data={})
                except Exception as e:
                    print(f"[Heartbeat] Error: {e}")

    def end_lease(self):
        self._stop_heartbeat.set()
        if self.lease_id:
            try:
                res = self._req(f"/lease/{self.lease_id}", method="DELETE")
                print(f"[Lease] Deleted: {res}")
                return res
            except Exception as e:
                print(f"[Lease] Delete error: {e}")
            finally:
                self.lease_id = None

    def launch(self):
        return self._req(f"/lease/{self.lease_id}/ops/launch", method="POST", data={})

    def tap(self, x, y):
        return self._req(f"/lease/{self.lease_id}/ops/tap", method="POST", data={"x": int(x), "y": int(y)})

    def swipe(self, x1, y1, x2, y2, duration_ms=300):
        return self._req(f"/lease/{self.lease_id}/ops/swipe", method="POST", data={
            "x1": int(x1), "y1": int(y1), "x2": int(x2), "y2": int(y2), "duration_ms": int(duration_ms)
        })

    def keyevent(self, keycode):
        return self._req(f"/lease/{self.lease_id}/ops/keyevent", method="POST", data={"keycode": int(keycode)})

    def type_text(self, text):
        return self._req(f"/lease/{self.lease_id}/ops/text", method="POST", data={"text": text})

    def clear_text(self):
        return self._req(f"/lease/{self.lease_id}/ops/clear_text", method="POST", data={})

    def ui_dump(self):
        res = self._req(f"/lease/{self.lease_id}/ops/ui_dump", method="POST", data={})
        return res.get("xml", "")

    def screenshot(self):
        res = self._req(f"/lease/{self.lease_id}/ops/screenshot", method="POST", data={})
        b64 = res.get("image", "")
        return base64.b64decode(b64)

    def push_media(self, files):
        boundary = "----WebKitFormBoundary" + os.urandom(16).hex()
        body = bytearray()
        for filename, content in files:
            body.extend(f"--{boundary}\r\n".encode("latin1"))
            body.extend(f'Content-Disposition: form-data; name="files"; filename="{filename}"\r\n'.encode("latin1"))
            body.extend(b"Content-Type: image/jpeg\r\n\r\n")
            body.extend(content)
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("latin1"))
        
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        return self._req(f"/lease/{self.lease_id}/ops/push_media", method="POST", data=bytes(body), headers=headers, content_type="multipart")

def parse_bounds(bounds_str):
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds_str)
    if m:
        x1, y1, x2, y2 = map(int, m.groups())
        return x1, y1, x2, y2, (x1 + x2) // 2, (y1 + y2) // 2
    return None

def find_nodes(xml_str, **kwargs):
    try:
        root = ElementTree.fromstring(xml_str)
    except Exception as e:
        print(f"XML parse error: {e}")
        return []
    
    matches = []
    for node in root.iter("node"):
        matched = True
        for k, v in kwargs.items():
            attr_val = node.get(k, "")
            if callable(v):
                if not v(attr_val):
                    matched = False
                    break
            else:
                if attr_val != v:
                    matched = False
                    break
        if matched:
            matches.append(node)
    return matches

def mask_text(txt):
    if not txt:
        return ""
    txt = re.sub(r"(\+?420\s*)?773\s*177\s*729", "‹телефон›", txt)
    txt = re.sub(r"\+?420\s*\d{3}\s*\d{3}\s*\d{3}", "‹телефон›", txt)
    txt = re.sub(r"(?<!\d)\d{9}(?!\d)", "‹телефон›", txt)
    txt = re.sub(r"(?<!\d)\d{3}\s*\d{2}(?!\d)", "‹индекс›", txt)
    return txt

def save_masked_xml(xml_content, filename):
    masked = mask_text(xml_content)
    with open(os.path.join(REPORT_DIR, filename), "w", encoding="utf-8") as f:
        f.write(masked)

def generate_tiny_jpegs():
    raw_red = base64.b64decode(
        '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/9oACAEBAAA/AH8A/9k='
    )
    raw_blue = base64.b64decode(
        '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAACAAIBAREA/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/9oACAEBAAA/AH8A/9k='
    )
    return [("probe_img1.jpg", raw_red), ("probe_img2.jpg", raw_blue)]

def run_probe():
    client = BrokerClient(API_BASE, TOKEN)
    step_log = []
    
    def log_step(selector_desc, result_desc):
        print(f"[Step] {selector_desc} -> {result_desc}")
        step_log.append({"selector": selector_desc, "result": result_desc})

    try:
        lease_id = client.start_lease()
        with open(os.path.join(REPORT_DIR, "lease_info.txt"), "w") as f:
            f.write(f"lease_id={lease_id}\npriority=interactive\noperation=client_a-bridge\n")

        print("=== Step 1: Launch application ===")
        res_launch = client.launch()
        log_step("POST /ops/launch", f"Launched {res_launch}")
        time.sleep(3)

        # Check notification dialog
        xml = client.ui_dump()
        save_masked_xml(xml, "ui_01_launch.xml")
        
        nodes = find_nodes(xml, resource_id=lambda s: "permission_deny_and_dont_ask_again_button" in s or "permission_deny_button" in s)
        if nodes:
            b = parse_bounds(nodes[0].get("bounds"))
            log_step(f"resource-id={nodes[0].get('resource-id')} bounds={nodes[0].get('bounds')}", "Dismiss notification permission")
            client.tap(b[4], b[5])
            time.sleep(2)
            xml = client.ui_dump()

        # Step 2: Navigate to new ad
        print("=== Step 2: Bottom nav new ad ===")
        nodes = find_nodes(xml, resource_id=lambda s: "bottom_nav_new_ad" in s)
        if not nodes:
            nodes = find_nodes(xml, text=lambda s: s in ["Add", "Přidat", "New ad"])
        if nodes:
            b = parse_bounds(nodes[0].get("bounds"))
            log_step(f"resource-id={nodes[0].get('resource-id')} bounds={nodes[0].get('bounds')}", "Tap bottom nav new ad")
            client.tap(b[4], b[5])
            time.sleep(2)
            xml = client.ui_dump()

        # Step 3: Carousel CONTINUE, CONTINUE, UNDERSTOOD
        print("=== Step 3: Carousel handling ===")
        for _ in range(5):
            xml = client.ui_dump()
            cont_nodes = find_nodes(xml, text="CONTINUE")
            if cont_nodes:
                b = parse_bounds(cont_nodes[0].get("bounds"))
                log_step(f"text=CONTINUE bounds={cont_nodes[0].get('bounds')}", "Tap CONTINUE")
                client.tap(b[4], b[5])
                time.sleep(1.5)
                continue
            
            und_nodes = find_nodes(xml, text="UNDERSTOOD")
            if und_nodes:
                b = parse_bounds(und_nodes[0].get("bounds"))
                log_step(f"text=UNDERSTOOD bounds={und_nodes[0].get('bounds')}", "Tap UNDERSTOOD")
                client.tap(b[4], b[5])
                time.sleep(2)
                break
            break

        # Check location dialog
        xml = client.ui_dump()
        loc_nodes = find_nodes(xml, resource_id=lambda s: "permission_deny_button" in s)
        if loc_nodes:
            b = parse_bounds(loc_nodes[0].get("bounds"))
            log_step(f"resource-id={loc_nodes[0].get('resource-id')} bounds={loc_nodes[0].get('bounds')}", "Deny location permission")
            client.tap(b[4], b[5])
            time.sleep(2)
            xml = client.ui_dump()

        save_masked_xml(xml, "ui_02_form_initial.xml")

        # Step 4: Fill form fields (Title, Description, Price)
        print("=== Step 4: Fill form fields ===")
        edit_nodes = find_nodes(xml, **{"class": "android.widget.EditText"})
        print(f"Found {len(edit_nodes)} EditText nodes")
        if len(edit_nodes) >= 3:
            # 1. Title
            tb = parse_bounds(edit_nodes[0].get("bounds"))
            client.tap(tb[4], tb[5])
            time.sleep(0.5)
            client.type_text("PROBE PHONEBROKER DELETE")
            log_step(f"EditText[0] bounds={edit_nodes[0].get('bounds')}", "Typed Title: PROBE PHONEBROKER DELETE")
            time.sleep(0.5)

            # 2. Description
            db = parse_bounds(edit_nodes[1].get("bounds"))
            client.tap(db[4], db[5])
            time.sleep(0.5)
            client.type_text("UI probe. Not a real offer. Please ignore.")
            log_step(f"EditText[1] bounds={edit_nodes[1].get('bounds')}", "Typed Description")
            time.sleep(0.5)

            # 3. Price
            pb = parse_bounds(edit_nodes[2].get("bounds"))
            client.tap(pb[4], pb[5])
            time.sleep(0.5)
            client.type_text("1")
            log_step(f"EditText[2] bounds={edit_nodes[2].get('bounds')}", "Typed Price: 1")
            time.sleep(0.5)
            
            client.keyevent(4) # Dismiss soft keyboard
            time.sleep(1)

        # Step 5: Select Section PC and Rubrika (Ostatní or on-screen non-GPU category)
        print("=== Step 5: Select Section PC and Rubrika ===")
        xml = client.ui_dump()
        save_masked_xml(xml, "ui_03_form_filled.xml")
        
        # 1. Open sections list
        sec_nodes = find_nodes(xml, text=lambda s: "select section" in s.lower() or s == "PC")
        if sec_nodes:
            sb = parse_bounds(sec_nodes[0].get("bounds"))
            log_step(f"text={sec_nodes[0].get('text')} bounds={sec_nodes[0].get('bounds')}", "Open sections list")
            client.tap(sb[4], sb[5])
            time.sleep(2)
            
            xml_sec = client.ui_dump()
            save_masked_xml(xml_sec, "ui_04_sections.xml")
            pc_nodes = find_nodes(xml_sec, text="PC")
            if pc_nodes:
                pc_b = parse_bounds(pc_nodes[0].get("bounds"))
                log_step(f"text=PC bounds={pc_nodes[0].get('bounds')}", "Select section PC")
                client.tap(pc_b[4], pc_b[5])
                time.sleep(2)

        # 2. Open categories (rubrika) list
        xml = client.ui_dump()
        cat_nodes = find_nodes(xml, text=lambda s: "select category" in s.lower() or "vyberte rubriku" in s.lower())
        if cat_nodes:
            cb = parse_bounds(cat_nodes[0].get("bounds"))
            log_step(f"text={cat_nodes[0].get('text')} bounds={cat_nodes[0].get('bounds')}", "Open category (rubrika) list")
            client.tap(cb[4], cb[5])
            time.sleep(2)
            
            xml_rub = client.ui_dump()
            save_masked_xml(xml_rub, "ui_05_rubrika.xml")
            
            # Look for Ostatní or any category on screen that is not Grafické karty
            # In PC categories: Klávesnice, Myši, Notebooky, Ostatní...
            # Let's scroll down once to find Ostatní at the bottom of the list
            client.swipe(540, 1800, 540, 600, 300)
            time.sleep(1.5)
            xml_rub_scrolled = client.ui_dump()
            ost_nodes = find_nodes(xml_rub_scrolled, text="Ostatní")
            if ost_nodes:
                ost_b = parse_bounds(ost_nodes[0].get("bounds"))
                log_step(f"text=Ostatní bounds={ost_nodes[0].get('bounds')}", "Select rubrika Ostatní")
                client.tap(ost_b[4], ost_b[5])
                time.sleep(2)
            else:
                # Pick any category not Grafické karty
                candidates = [n for n in find_nodes(xml_rub, text=lambda s: len(s) > 0) if "Grafick" not in n.get('text') and n.get('text') not in ["Categories", "Select category", "All categories"]]
                if candidates:
                    target_cat = candidates[0]
                    tcb = parse_bounds(target_cat.get("bounds"))
                    log_step(f"text={target_cat.get('text')} bounds={target_cat.get('bounds')}", f"Select rubrika {target_cat.get('text')}")
                    client.tap(tcb[4], tcb[5])
                    time.sleep(2)

        # Step 6: Photo screen Step 1 - Record existing photos in gallery
        print("=== Step 6: Open gallery to inspect existing photos ===")
        xml = client.ui_dump()
        add_photo_nodes = find_nodes(xml, text="Add photos")
        if not add_photo_nodes:
            add_photo_nodes = find_nodes(xml, text=lambda s: "photo" in s.lower() or "fot" in s.lower())
        if add_photo_nodes:
            ap_b = parse_bounds(add_photo_nodes[0].get("bounds"))
            log_step(f"text={add_photo_nodes[0].get('text')} bounds={add_photo_nodes[0].get('bounds')}", "Open photos screen (0/20)")
            client.tap(ap_b[4], ap_b[5])
            time.sleep(2)

        # On photos screen (0/20, Drag & drop to rearrange)
        xml = client.ui_dump()
        save_masked_xml(xml, "ui_06_photos_screen_0_20.xml")
        
        # Tap Add photo tile in upper part (bounds [172,666][232,706])
        add_tiles = find_nodes(xml, text="Add")
        upper_add = None
        for n in add_tiles:
            b = parse_bounds(n.get("bounds"))
            if b and b[5] < 1800:
                upper_add = n
                break
        
        if upper_add is not None:
            u_b = parse_bounds(upper_add.get("bounds"))
            log_step(f"text=Add (upper tile) bounds={upper_add.get('bounds')}", "Tap Add photo tile")
            client.tap(u_b[4], u_b[5])
            time.sleep(2)

        # Bottom sheet: Choose from gallery
        xml = client.ui_dump()
        save_masked_xml(xml, "ui_07_bottom_sheet.xml")
        choose_gal = find_nodes(xml, text="Choose from gallery")
        if choose_gal:
            cg_b = parse_bounds(choose_gal[0].get("bounds"))
            log_step(f"text=Choose from gallery bounds={choose_gal[0].get('bounds')}", "Open gallery")
            client.tap(cg_b[4], cg_b[5])
            time.sleep(3)

        # System gallery picker
        xml = client.ui_dump()
        save_masked_xml(xml, "ui_08_gallery_existing.xml")
        
        existing_nodes = find_nodes(xml, **{"content-desc": lambda s: "Photo taken on" in s})
        existing_bounds = [n.get("bounds") for n in existing_nodes]
        print(f"Recorded {len(existing_nodes)} existing photos in gallery (bounds: {existing_bounds})")
        with open(os.path.join(REPORT_DIR, "existing_photos.txt"), "w") as f:
            for n in existing_nodes:
                f.write(f"desc='{n.get('content-desc')}' bounds={n.get('bounds')}\n")

        # Return back to form without selecting
        print("Returning to form before push_media...")
        # In PhotoPicker, tap outside bottom sheet to dismiss
        client.tap(540, 200)
        time.sleep(1.5)
        xml = client.ui_dump()
        # If still in photopicker, press BACK
        if "photopicker" in xml:
            client.keyevent(4)
            time.sleep(1.5)
            xml = client.ui_dump()
        
        # If on bottom sheet with CANCEL
        cancel_nodes = find_nodes(xml, text="CANCEL")
        if cancel_nodes:
            c_b = parse_bounds(cancel_nodes[0].get("bounds"))
            client.tap(c_b[4], c_b[5])
            time.sleep(1)
            xml = client.ui_dump()
        
        # If on Bazos Photos screen (has Back arrow with content-desc="Back")
        back_nodes = find_nodes(xml, **{"content-desc": "Back"})
        if back_nodes:
            bb = parse_bounds(back_nodes[0].get("bounds"))
            client.tap(bb[4], bb[5])
            time.sleep(1.5)
            xml = client.ui_dump()
        elif find_nodes(xml, text=lambda s: "0/20" in s):
            client.keyevent(4)
            time.sleep(1.5)
            xml = client.ui_dump()

        print(f"Back on form verified: {'Ad submitting' in xml}")

        # Step 7: Push media
        print("=== Step 7: Push two tiny JPEGs via push_media ===")
        files = generate_tiny_jpegs()
        res_push = client.push_media(files)
        print(f"Push media response: {res_push}")
        with open(os.path.join(REPORT_DIR, "push_media.json"), "w") as f:
            json.dump(res_push, f, indent=2)
        log_step("POST /ops/push_media", f"Pushed {res_push.get('pushed')} via {res_push.get('method')}")
        time.sleep(2)

        # Step 8: Re-open gallery to select new photos
        print("=== Step 8: Re-open gallery to select new photos ===")
        xml = client.ui_dump()
        add_photo_nodes = find_nodes(xml, text="Add photos")
        if add_photo_nodes:
            ap_b = parse_bounds(add_photo_nodes[0].get("bounds"))
            log_step(f"text={add_photo_nodes[0].get('text')} bounds={add_photo_nodes[0].get('bounds')}", "Open photos screen (0/20)")
            client.tap(ap_b[4], ap_b[5])
            time.sleep(2)
            xml = client.ui_dump()

        add_tiles = find_nodes(xml, text="Add")
        for n in add_tiles:
            b = parse_bounds(n.get("bounds"))
            if b and b[5] < 1800:
                log_step(f"text=Add (upper tile) bounds={n.get('bounds')}", "Tap Add photo tile")
                client.tap(b[4], b[5])
                time.sleep(2)
                break

        xml = client.ui_dump()
        choose_gal = find_nodes(xml, text="Choose from gallery")
        if choose_gal:
            cg_b = parse_bounds(choose_gal[0].get("bounds"))
            log_step(f"text=Choose from gallery bounds={choose_gal[0].get('bounds')}", "Open gallery")
            client.tap(cg_b[4], cg_b[5])
            time.sleep(3)

        # In gallery with new photos
        xml = client.ui_dump()
        save_masked_xml(xml, "ui_09_gallery_with_new.xml")
        
        all_photo_nodes = find_nodes(xml, **{"content-desc": lambda s: "Photo taken on" in s})
        print(f"Found {len(all_photo_nodes)} photo nodes total in PhotoPicker")
        
        # Select first two photos in the grid (newest pushed photos)
        for idx in range(min(2, len(all_photo_nodes))):
            n = all_photo_nodes[idx]
            nb = parse_bounds(n.get("bounds"))
            log_step(f"Photo[{idx}] content-desc='{n.get('content-desc')}' bounds={n.get('bounds')}", "Tap to select photo")
            client.tap(nb[4], nb[5])
            time.sleep(1)

        # Step 9: Capture confirmation screen & inspect button attributes
        print("=== Step 9: Inspect confirmation button ===")
        xml_confirm = client.ui_dump()
        save_masked_xml(xml_confirm, "ui_10_gallery_selection.xml")
        
        img_confirm = client.screenshot()
        with open(os.path.join(REPORT_DIR, "confirm_before.png"), "wb") as f:
            f.write(img_confirm)

        # Locate Done button in PhotoPicker:
        # Node: text='Done' bounds=[864,2166][942,2216], parent container bounds=[798,2125][1008,2257], clickable=true
        done_text_nodes = find_nodes(xml_confirm, text="Done")
        confirm_btn_info = {}
        target_tap_coords = (903, 2191) # Center of [798,2125][1008,2257]
        
        if done_text_nodes:
            tn = done_text_nodes[0]
            tb = parse_bounds(tn.get("bounds"))
            click_containers = find_nodes(xml_confirm, clickable="true", **{"class": "android.view.View"})
            parent_container = None
            for cc in click_containers:
                cb = parse_bounds(cc.get("bounds"))
                if cb and cb[0] <= tb[0] and cb[1] <= tb[1] and cb[2] >= tb[2] and cb[3] >= tb[3]:
                    parent_container = cc
                    break
            
            confirm_btn_info = {
                "text": tn.get("text"),
                "resource-id": tn.get("resource-id", ""),
                "content-desc": tn.get("content-desc", ""),
                "clickable": tn.get("clickable"),
                "bounds": tn.get("bounds"),
                "container_class": parent_container.get("class") if parent_container is not None else "",
                "container_clickable": parent_container.get("clickable") if parent_container is not None else "",
                "container_bounds": parent_container.get("bounds") if parent_container is not None else ""
            }
            if parent_container is not None:
                pcb = parse_bounds(parent_container.get("bounds"))
                target_tap_coords = (pcb[4], pcb[5])
            else:
                target_tap_coords = (tb[4], tb[5])
            print(f"Confirmation button found: {confirm_btn_info}")

        with open(os.path.join(REPORT_DIR, "confirm_button.txt"), "w") as f:
            for k, v in confirm_btn_info.items():
                f.write(f"{k}={v}\n")

        # Tap confirmation button
        log_step(f"Confirmation button Done bounds={confirm_btn_info.get('bounds')}", f"Tap Done button at {target_tap_coords}")
        client.tap(target_tap_coords[0], target_tap_coords[1])
        time.sleep(3)

        # Step 10: App photo screen after confirmation (counter check, DONE button)
        print("=== Step 10: Verify app photo screen after confirmation ===")
        xml_post_confirm = client.ui_dump()
        save_masked_xml(xml_post_confirm, "ui_11_post_confirm_photos.xml")
        
        counter_nodes = find_nodes(xml_post_confirm, text=lambda s: bool(re.search(r"\d+/20", s)))
        counter_text = counter_nodes[0].get("text") if counter_nodes else "not found"
        print(f"Photo counter after confirmation: {counter_text}")

        # Ready button on Bazos Photos screen (text="DONE", bounds=[44,2039][1036,2171])
        done_app_nodes = find_nodes(xml_post_confirm, text="DONE")
        done_text = done_app_nodes[0].get("text") if done_app_nodes else "not found"
        print(f"Ready button on photo screen: {done_text}")
        if done_app_nodes:
            db = parse_bounds(done_app_nodes[0].get("bounds"))
            log_step(f"text=DONE bounds={done_app_nodes[0].get('bounds')}", "Tap DONE on Bazos Photos screen to return to form")
            client.tap(db[4], db[5])
            time.sleep(2)

        # Step 11: Form verification & Scroll to ADD AD
        print("=== Step 11: Form verification & ADD AD ===")
        xml_form_ready = client.ui_dump()
        save_masked_xml(xml_form_ready, "ui_12_form_ready_to_submit.xml")
        
        form_counter_nodes = find_nodes(xml_form_ready, text=lambda s: bool(re.search(r"\d+/20", s)))
        form_counter = form_counter_nodes[0].get("text") if form_counter_nodes else "not found"
        print(f"Photo counter on form: {form_counter}")

        # Scroll down form to find ADD AD
        print("Scrolling down form to find ADD AD...")
        client.swipe(540, 1800, 540, 600, 300)
        time.sleep(2)
        
        xml_form_scrolled = client.ui_dump()
        save_masked_xml(xml_form_scrolled, "ui_12b_form_scrolled.xml")
        
        add_ad_nodes = find_nodes(xml_form_scrolled, text="ADD AD")
        if not add_ad_nodes:
            client.swipe(540, 1800, 540, 800, 300)
            time.sleep(2)
            xml_form_scrolled = client.ui_dump()
            save_masked_xml(xml_form_scrolled, "ui_12c_form_scrolled_more.xml")
            add_ad_nodes = find_nodes(xml_form_scrolled, text="ADD AD")

        add_ad_taps = 0
        if add_ad_nodes and form_counter != "0/20":
            aab = parse_bounds(add_ad_nodes[0].get("bounds"))
            log_step(f"text=ADD AD bounds={add_ad_nodes[0].get('bounds')}", "Tap ADD AD (exactly once)")
            client.tap(aab[4], aab[5])
            add_ad_taps = 1
            print("ADD AD tapped exactly once!")
        else:
            print(f"Warning: Cannot tap ADD AD. add_ad_nodes={len(add_ad_nodes)}, counter={form_counter}")

        with open(os.path.join(REPORT_DIR, "add_ad.txt"), "w") as f:
            f.write(f"taps={add_ad_taps}\n")

        # Step 12: Capture final screens (at ~1s and after stabilization)
        print("=== Step 12: Final screenshots and UI captures ===")
        time.sleep(1)
        img_final1 = client.screenshot()
        with open(os.path.join(REPORT_DIR, "final_1.png"), "wb") as f:
            f.write(img_final1)
        xml_final1 = client.ui_dump()
        save_masked_xml(xml_final1, "ui_13_final_1s.xml")
        log_step("Screenshot & UI dump at ~1s", "Captured final_1")

        # Wait for interface to settle (up to 15s)
        prev_xml = xml_final1
        final_xml = xml_final1
        for poll_idx in range(5):
            time.sleep(3)
            cur_xml = client.ui_dump()
            save_masked_xml(cur_xml, f"ui_14_settle_{poll_idx+1}.xml")
            if cur_xml == prev_xml:
                print(f"UI stabilized at poll {poll_idx+1}")
                final_xml = cur_xml
                break
            prev_xml = cur_xml
            final_xml = cur_xml

        img_final2 = client.screenshot()
        with open(os.path.join(REPORT_DIR, "final_2.png"), "wb") as f:
            f.write(img_final2)
        save_masked_xml(final_xml, "ui_15_final_settled.xml")
        log_step("Screenshot & UI dump settled", "Captured final_2")

        # Analyze visible texts on final screen
        root_final = ElementTree.fromstring(final_xml)
        visible_texts = []
        for n in root_final.iter("node"):
            t = n.get("text", "").strip()
            if t:
                visible_texts.append(mask_text(t))
        
        unique_texts = []
        for t in visible_texts:
            if t not in unique_texts:
                unique_texts.append(t)

        with open(os.path.join(REPORT_DIR, "visible_texts.txt"), "w", encoding="utf-8") as f:
            for t in unique_texts:
                f.write(f"{t}\n")

        # Check keywords
        keywords = ["error", "failed", "required", "chyba", "vyplňte", "did not", "byl vložen"]
        found_keywords = {}
        full_text_lower = " ".join(unique_texts).lower()
        for kw in keywords:
            found_keywords[kw] = kw in full_text_lower

        outcome_status = "unknown"
        if "byl vložen" in full_text_lower or "inzerát byl vložen" in full_text_lower:
            outcome_status = "success"
        elif any(found_keywords[k] for k in ["error", "failed", "required", "chyba", "vyplňte", "did not"]):
            outcome_status = "validation_error"
        elif "Ad submitting" in unique_texts:
            outcome_status = "form_still_open"

        # Compile summary.txt
        summary_content = [
            "=== BAZOS SUBMIT SCREEN PROBE SUMMARY ===",
            f"lease_id: {lease_id}",
            f"priority: interactive",
            f"operation: client_a-bridge",
            f"push_media_method: {res_push.get('method')}",
            f"push_media_pushed: {res_push.get('pushed')}",
            "",
            "--- Confirmation Button (Gallery Picker) ---",
            f"text: {confirm_btn_info.get('text', 'не снято')}",
            f"resource-id: {confirm_btn_info.get('resource-id', 'не снято')}",
            f"content-desc: {confirm_btn_info.get('content-desc', 'не снято')}",
            f"clickable: {confirm_btn_info.get('clickable', 'не снято')}",
            f"bounds: {confirm_btn_info.get('bounds', 'не снято')}",
            f"container_class: {confirm_btn_info.get('container_class', 'не снято')}",
            f"container_clickable: {confirm_btn_info.get('container_clickable', 'не снято')}",
            f"container_bounds: {confirm_btn_info.get('container_bounds', 'не снято')}",
            "",
            "--- Photo Counters ---",
            f"counter_before: 0/20",
            f"counter_after_confirm: {counter_text}",
            f"counter_on_form: {form_counter}",
            f"photo_ready_button: {done_text}",
            "",
            "--- ADD AD Action ---",
            f"add_ad_taps: {add_ad_taps}",
            f"probe_title: PROBE PHONEBROKER DELETE",
            "",
            "--- Final Screen Analysis ---",
            f"outcome_status: {outcome_status}",
            f"keywords_found: {json.dumps(found_keywords, ensure_ascii=False)}",
            "visible_texts:",
        ]
        for t in unique_texts:
            summary_content.append(f"  - {t}")

        summary_file = os.path.join(REPORT_DIR, "summary.txt")
        with open(summary_file, "w", encoding="utf-8") as f:
            f.write("\n".join(summary_content) + "\n")

        print("=== Probe run completed successfully! ===")
        print(f"Summary written to: {summary_file}")

    finally:
        print("Cleaning up lease...")
        client.end_lease()

if __name__ == "__main__":
    run_probe()
