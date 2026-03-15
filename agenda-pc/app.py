from flask import Flask, render_template, jsonify, request
import json
import threading
import os
from datetime import datetime
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
import io

app = Flask(__name__)
app.config['PROPAGATE_EXCEPTIONS'] = True
SCOPES = ['https://www.googleapis.com/auth/drive']
CREDENTIALS_FILE = os.path.join(os.path.dirname(__file__), 'credentials.json')
TOKEN_FILE = os.path.join(os.path.dirname(__file__), 'token.json')
DRIVE_FOLDER_NAME = 'AgendaSync'
DATA_FILENAME = 'agenda_data.json'
LOCAL_CACHE = os.path.join(os.path.dirname(__file__), 'agenda_data.json')




def get_drive_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, 'w') as f:
            f.write(creds.to_json())
    return build('drive', 'v3', credentials=creds)


def get_or_create_folder(service):
    results = service.files().list(
        q=f"name='{DRIVE_FOLDER_NAME}' and mimeType='application/vnd.google-apps.folder' and trashed=false",
        fields="files(id, name)"
    ).execute()
    files = results.get('files', [])
    if files:
        return files[0]['id']
    folder = service.files().create(
        body={'name': DRIVE_FOLDER_NAME,
              'mimeType': 'application/vnd.google-apps.folder'},
        fields='id'
    ).execute()
    return folder['id']


def get_file_id(service, folder_id, filename):
    results = service.files().list(
        q=f"name='{filename}' and '{folder_id}' in parents and trashed=false",
        fields="files(id, name)"
    ).execute()
    files = results.get('files', [])
    return files[0]['id'] if files else None


def download_from_drive():
    try:
        service = get_drive_service()
        folder_id = get_or_create_folder(service)
        file_id = get_file_id(service, folder_id, DATA_FILENAME)
        if not file_id:
            return {"events": [], "habits": []}
        request_drive = service.files().get_media(fileId=file_id)
        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request_drive)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        buffer.seek(0)
        data = json.loads(buffer.read().decode('utf-8'))
        with open(LOCAL_CACHE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return data
    except Exception as e:
        print(f"Error descargando de Drive: {e}")
        if os.path.exists(LOCAL_CACHE):
            with open(LOCAL_CACHE, 'r', encoding='utf-8') as f:
                return json.load(f)
        return {"events": [], "habits": []}


def upload_to_drive(data):
    try:
        service = get_drive_service()
        folder_id = get_or_create_folder(service)
        file_id = get_file_id(service, folder_id, DATA_FILENAME)
        content = json.dumps(data, ensure_ascii=False,
                             indent=2).encode('utf-8')
        media = MediaIoBaseUpload(io.BytesIO(
            content), mimetype='application/json')
        if file_id:
            service.files().update(fileId=file_id, media_body=media).execute()
        else:
            service.files().create(
                body={'name': DATA_FILENAME, 'parents': [folder_id]},
                media_body=media,
                fields='id'
            ).execute()
        print("Drive actualizado OK")
        return True
    except Exception as e:
        print(f"Error subiendo a Drive: {e}")
        return False


def save_data(data):
    # Guardar localmente de forma síncrona
    with open(LOCAL_CACHE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    # Subir a Drive en background con copia de los datos — no toca el archivo local
    data_copy = json.loads(json.dumps(data))
    threading.Thread(target=upload_to_drive, args=(
        data_copy,), daemon=True).start()


def load_data():
    if os.path.exists(LOCAL_CACHE):
        with open(LOCAL_CACHE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if 'templates' not in data:
            data['templates'] = []
        return data
    return {"events": [], "habits": [], "templates": []}


def new_date_with_time(original_ts, new_time_ts, sample_ts):
    """Mantiene la fecha del original pero aplica la hora del nuevo timestamp"""
    original = datetime.fromtimestamp(original_ts / 1000)
    new_time = datetime.fromtimestamp(new_time_ts / 1000)
    sample = datetime.fromtimestamp(sample_ts / 1000)
    # Calcular offset de hora entre sample y new_time
    hour_offset = (new_time.hour * 60 + new_time.minute) - \
        (sample.hour * 60 + sample.minute)
    orig_minutes = original.hour * 60 + original.minute + hour_offset
    new_hour = orig_minutes // 60
    new_minute = orig_minutes % 60
    result = original.replace(hour=new_hour, minute=new_minute)
    return int(result.timestamp() * 1000)


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/events/bulk', methods=['POST'])
def create_events_bulk():
    data = load_data()
    new_events = request.json
    now = int(datetime.now().timestamp() * 1000)
    created = []
    for i, event in enumerate(new_events):
        event['id'] = now + i
        event['created_at'] = now
        event['updated_at'] = now
        event['status'] = 'pending'
        data['events'].append(event)
        created.append(event)
    save_data(data)
    return jsonify({'ok': True, 'count': len(new_events), 'events': created})


@app.route('/api/sync', methods=['POST'])
def sync_from_drive():
    data = download_from_drive()
    return jsonify({"ok": True, "count": len(data.get('events', []))})


@app.route('/api/events', methods=['GET'])
def get_events():
    data = load_data()
    return jsonify(data.get('events', []))


@app.route('/api/events', methods=['POST'])
def create_event():
    data = load_data()
    event = request.json
    event['id'] = int(datetime.now().timestamp() * 1000)
    event['created_at'] = event['id']
    event['updated_at'] = event['id']
    event['status'] = 'pending'
    data['events'].append(event)
    save_data(data)
    return jsonify(event)


@app.route('/api/events/<int:event_id>', methods=['PUT'])
def update_event(event_id):
    data = load_data()
    for i, e in enumerate(data['events']):
        if e['id'] == event_id:
            data['events'][i] = {
                **e, **request.json, 'updated_at': int(datetime.now().timestamp() * 1000)}
            save_data(data)
            return jsonify(data['events'][i])
    return jsonify({'error': 'not found'}), 404



# ── TEMPLATES ──────────────────────────────────────────────────────────────

@app.route('/api/templates', methods=['GET'])
def get_templates():
    data = load_data()
    return jsonify(data.get('templates', []))


@app.route('/api/templates', methods=['POST'])
def create_template():
    data = load_data()
    template = request.json
    template['id'] = int(datetime.now().timestamp() * 1000)
    data['templates'].append(template)
    save_data(data)
    return jsonify(template)


@app.route('/api/templates/<int:template_id>', methods=['PUT'])
def update_template(template_id):
    data = load_data()
    for i, t in enumerate(data['templates']):
        if t['id'] == template_id:
            data['templates'][i] = {**t, **request.json, 'id': template_id}
            save_data(data)
            return jsonify(data['templates'][i])
    return jsonify({'error': 'not found'}), 404


@app.route('/api/templates/<int:template_id>', methods=['DELETE'])
def delete_template(template_id):
    data = load_data()
    data['templates'] = [t for t in data['templates'] if t['id'] != template_id]
    save_data(data)
    return jsonify({'ok': True})


# ── EVENTOS CON HIJAS ───────────────────────────────────────────────────────

@app.route('/api/events/<int:event_id>/children', methods=['GET'])
def get_children(event_id):
    data = load_data()
    children = [e for e in data['events'] if e.get('parent_id') == event_id]
    return jsonify(children)


@app.route('/api/events/<int:event_id>/children', methods=['POST'])
def add_child(event_id):
    data = load_data()
    # Verificar que el padre existe
    parent = next((e for e in data['events'] if e['id'] == event_id), None)
    if not parent:
        return jsonify({'error': 'parent not found'}), 404
    child = request.json
    now = int(datetime.now().timestamp() * 1000)
    child['id'] = now
    child['created_at'] = now
    child['updated_at'] = now
    child['status'] = 'pending'
    child['parent_id'] = event_id
    child['depth'] = (parent.get('depth') or 0) + 1
    child['type'] = 'child'
    # Verificar colisión
    collision = check_collision(data['events'], child)
    data['events'].append(child)
    save_data(data)
    return jsonify({'event': child, 'collision': collision})


def check_collision(events, new_event):
    """Retorna el título de la tarea con la que colisiona, o None"""
    if not new_event.get('start_time') or not new_event.get('end_time'):
        return None
    for e in events:
        if e.get('id') == new_event.get('id'):
            continue
        if e.get('status') == 'done':
            continue
        if not e.get('start_time') or not e.get('end_time'):
            continue
        # Mismo día
        e_start = datetime.fromtimestamp(e['start_time'] / 1000)
        n_start = datetime.fromtimestamp(new_event['start_time'] / 1000)
        if e_start.date() != n_start.date():
            continue
        # Solapamiento
        if new_event['start_time'] < e['end_time'] and new_event['end_time'] > e['start_time']:
            return e.get('title', 'otra tarea')
    return None


@app.route('/api/events/<int:event_id>/move', methods=['PUT'])
def move_event_with_children(event_id):
    """Mueve un evento y desplaza sus hijas el mismo delta"""
    data = load_data()
    updates = request.json
    parent = next((e for e in data['events'] if e['id'] == event_id), None)
    if not parent:
        return jsonify({'error': 'not found'}), 404

    delta_start = 0
    delta_end = 0
    if updates.get('start_time') and parent.get('start_time'):
        delta_start = updates['start_time'] - parent['start_time']
    if updates.get('end_time') and parent.get('end_time'):
        delta_end = updates['end_time'] - parent['end_time']

    now = int(datetime.now().timestamp() * 1000)
    collisions = []

    for i, e in enumerate(data['events']):
        if e['id'] == event_id:
            data['events'][i] = {**e, **updates, 'updated_at': now}
        elif e.get('parent_id') == event_id:
            # Mover hija con el mismo delta
            updated_child = {**e, 'updated_at': now}
            if delta_start and e.get('start_time'):
                updated_child['start_time'] = e['start_time'] + delta_start
            if delta_end and e.get('end_time'):
                updated_child['end_time'] = e['end_time'] + delta_end
            col = check_collision(data['events'], updated_child)
            if col:
                collisions.append({'child': e.get('title'), 'conflicts_with': col})
            data['events'][i] = updated_child

    save_data(data)
    return jsonify({'ok': True, 'collisions': collisions})


@app.route('/api/events/<int:event_id>', methods=['DELETE'])
def delete_event(event_id):
    data = load_data()
    # Borrar hijas recursivamente
    def collect_ids(eid):
        ids = {eid}
        for e in data['events']:
            if e.get('parent_id') == eid:
                ids |= collect_ids(e['id'])
        return ids
    to_delete = collect_ids(event_id)
    data['events'] = [e for e in data['events'] if e['id'] not in to_delete]
    save_data(data)
    return jsonify({'ok': True})




@app.route('/api/events/replace', methods=['POST'])
def replace_events():
    data = load_data()
    data['events'] = request.json
    save_data(data)
    return jsonify({'ok': True})


@app.route('/api/events/series/<int:recurrence_id>', methods=['PUT'])
def update_series(recurrence_id):
    data = load_data()
    updates = request.json
    propagate_fields = ['title', 'color', 'priority', 'status']

    # Extraer solo la hora del nuevo start_time y end_time
    new_start_hour = new_start_min = new_end_hour = new_end_min = None
    if updates.get('start_time'):
        t = datetime.fromtimestamp(updates['start_time'] / 1000)
        new_start_hour, new_start_min = t.hour, t.minute
    if updates.get('end_time'):
        t = datetime.fromtimestamp(updates['end_time'] / 1000)
        new_end_hour, new_end_min = t.hour, t.minute

    for i, e in enumerate(data['events']):
        if str(e.get('recurrence_id', '')) == str(recurrence_id):
            for field in propagate_fields:
                if field in updates:
                    data['events'][i][field] = updates[field]
            # Aplicar hora nueva manteniendo la fecha original de cada instancia
            if new_start_hour is not None and e.get('start_time'):
                orig = datetime.fromtimestamp(e['start_time'] / 1000)
                result = orig.replace(
                    hour=new_start_hour, minute=new_start_min)
                data['events'][i]['start_time'] = int(
                    result.timestamp() * 1000)
            if new_end_hour is not None and e.get('end_time'):
                orig = datetime.fromtimestamp(e['end_time'] / 1000)
                result = orig.replace(hour=new_end_hour, minute=new_end_min)
                data['events'][i]['end_time'] = int(result.timestamp() * 1000)
            data['events'][i]['updated_at'] = int(
                datetime.now().timestamp() * 1000)

    save_data(data)
    return jsonify({'ok': True})


@app.route('/api/events/series/<int:recurrence_id>', methods=['DELETE'])
def delete_series(recurrence_id):
    data = load_data()
    data['events'] = [e for e in data['events'] if str(
        e.get('recurrence_id', '')) != str(recurrence_id)]
    save_data(data)
    return jsonify({'ok': True})


@app.route('/api/export', methods=['GET'])
def export_for_app():
    data = load_data()
    export = {
        "version": 1,
        "exported_at": int(datetime.now().timestamp() * 1000),
        "data": {
            "events": data.get('events', []),
            "habits": data.get('habits', []),
            "habit_logs": []
        },
        "audio_files": []
    }
    from flask import Response
    return Response(
        json.dumps(export, ensure_ascii=False, indent=2),
        mimetype='application/json',
        headers={'Content-Disposition': 'attachment; filename=agenda_export.json'}
    )


if __name__ == '__main__':
    app.run(debug=True, port=5000)
