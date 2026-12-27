"""Opt-in browser GPS pilot. Separate, private, append-only Sheets storage.

A signed, expiring capability can submit positions only for one trip. Only
administrators may view points. Terminal events are irreversible and win over
later/in-flight writes. No tracking starts before explicit device consent.
"""
import hashlib
import hmac
import math
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, Field

from api.lr_access import lr_identity, row_is_active

SHEET = 'GPS Tracking Events'
HEADERS = ['TripId', 'LR', 'Kind', 'TimeUTC', 'TokenHash', 'ExpiresUTC', 'Latitude', 'Longitude', 'AccuracyM']
RANGE = f"'{SHEET}'!A1:I"
LIFE = timedelta(hours=72)
MIN_GAP = timedelta(seconds=90)
STALE = timedelta(minutes=6)
ACTIVE_LIMIT = 5


def enabled():
    return os.getenv('GPS_TRACKING_ENABLED', '').strip().casefold() in {'1', 'true', 'yes'}


def now_utc():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.isoformat(timespec='seconds')


def parse_time(value):
    return datetime.fromisoformat(str(value))


def canonical_lr(value):
    ident = lr_identity(value)
    return f'BLR-{ident[0]}-{ident[1]:04d}' if ident and ident[0] is not None else None


def is_transit(status):
    return str(status).strip().casefold() in {'in transit', 'delayed'}


def secret_serializer():
    secret = os.getenv('SESSION_SECRET', '')
    if len(secret) < 32 or secret == 'change-me-in-vercel-env':
        raise HTTPException(503, 'GPS tracking requires a secure configured session secret.')
    return URLSafeTimedSerializer(secret, salt='blr-gps-driver-capability-v1', signer_kwargs={'digest_method': hashlib.sha256})


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def states(values):
    if not values or values[0] != HEADERS:
        raise HTTPException(409, 'Tracking storage header does not match. No tracking data was written.')
    trips = {}
    for raw in values[1:]:
        row = list(raw) + [''] * max(0, len(HEADERS) - len(raw))
        trip, lr, kind, time, digest, expiry, lat, lon, accuracy = row[:9]
        if kind == 'create' and trip not in trips:
            trips[trip] = dict(id=trip, lr=lr, digest=digest, expires=expiry, created=time, consent='', stopped='', points=[])
        elif trip in trips:
            t = trips[trip]
            if t['stopped']:
                continue
            if kind in ('stop', 'revoke'):
                t['stopped'] = time
            elif parse_time(time) >= parse_time(t['expires']):
                continue
            elif kind == 'consent' and not t['consent']:
                t['consent'] = time
            elif kind == 'point' and t['consent']:
                t['points'].append(dict(time=time, latitude=float(lat), longitude=float(lon), accuracy=float(accuracy)))
    return trips


def expired(t, now):
    return now >= parse_time(t['expires'])


def current_trip(trips, lr, now):
    # Earliest surviving link wins if two admins issue simultaneously.
    return next((t for t in trips.values() if t['lr'] == lr and not t['stopped'] and not expired(t, now)), None)


def append_event(service, sheet_id, row):
    service.spreadsheets().values().append(spreadsheetId=sheet_id, range=RANGE,
        valueInputOption='RAW', insertDataOption='INSERT_ROWS', body={'values':[row]}).execute()


def public_state(t, now, in_transit=True):
    last = t['points'][-1] if t['points'] else None
    if t['stopped']:
        status = 'Stopped'
    elif expired(t, now):
        status = 'Expired'
    elif not in_transit:
        status = 'Trip closed'
    elif not t['consent']:
        status = 'Awaiting driver consent'
    elif not last:
        status = 'Awaiting GPS fix'
    elif now - parse_time(last['time']) > STALE:
        status = 'Stale / offline'
    else:
        status = 'Sharing'
    return {'id':t['id'], 'lr':t['lr'], 'status':status, 'expires':t['expires'],
            'last':last, 'trail':t['points'][-24:]}


class CreateTrip(BaseModel):
    lr_number: str = Field(min_length=1, max_length=40)


class DriverEvent(BaseModel):
    token: str = Field(min_length=10, max_length=512)
    action: str = Field(max_length=12)
    latitude: float | None = None
    longitude: float | None = None
    accuracy: float | None = None


def router(get_user, get_service):
    api = APIRouter()

    def require_enabled():
        if not enabled():
            raise HTTPException(404, 'GPS tracking pilot is disabled.')
        return secret_serializer()

    def admin(request):
        require_enabled()
        user = get_user(request)
        if not user:
            raise HTTPException(401, 'Authentication required.')
        if user['role'] != 'admin':
            raise HTTPException(403, 'GPS tracking is restricted to administrators.')
        return user

    def storage():
        sheet_id = os.getenv('GPS_TRACKING_SPREADSHEET_ID', '').strip()
        live = os.getenv('SPREADSHEET_ID', '').strip()
        if not sheet_id or not live or sheet_id == live:
            raise HTTPException(503, 'Configure a separate private GPS tracking spreadsheet; never use the LR ledger spreadsheet.')
        return get_service(), sheet_id

    def load(service, sheet_id):
        meta = service.spreadsheets().get(spreadsheetId=sheet_id, fields='sheets(properties(title))').execute()
        if not any(s.get('properties',{}).get('title') == SHEET for s in meta.get('sheets',[])):
            return None
        return states(service.spreadsheets().values().get(spreadsheetId=sheet_id, range=RANGE,
                            valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[]))

    def require_storage(service, sheet_id):
        trips = load(service, sheet_id)
        if trips is None:
            raise HTTPException(409, 'Initialize the private tracking tab first.')
        return trips

    def ledger(service):
        # Read-only; any unknown/inactive/closed LR is ineligible.
        rows = service.spreadsheets().values().get(spreadsheetId=os.environ['SPREADSHEET_ID'],
            range="'LR Traffic Tracker'!A10:AH", valueRenderOption='UNFORMATTED_VALUE').execute().get('values',[])
        out = {}
        for row in rows:
            if row_is_active(row) and (lr := canonical_lr(row[0])):
                if lr in out:
                    out[lr]['eligible'] = False  # ambiguous duplicate LR: fail closed
                else:
                    out[lr] = dict(lr=lr, eligible=is_transit(row[1]), origin=str(row[3]), destination=str(row[4]), vehicle=str(row[12]) if len(row)>12 else '')
        return out

    @api.get('/driver-track', response_class=HTMLResponse)
    def driver_page():
        require_enabled()
        html=(Path(__file__).resolve().parent.parent/'templates'/'driver_track.html').read_text(encoding='utf-8')
        return HTMLResponse(html, headers={'Referrer-Policy':'no-referrer','X-Frame-Options':'DENY',
            'Permissions-Policy':'geolocation=(self)', 'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})

    @api.get('/api/tracking')
    def overview(request: Request):
        admin(request)
        try:
            service, sheet_id = storage()
            trips = load(service, sheet_id)
            if trips is None:
                return {'ready':False,'trips':[], 'eligible':[]}
            lrs, now = ledger(service), now_utc()
            return {'ready':True, 'eligible':[v for v in lrs.values() if v['eligible'] and not current_trip(trips,v['lr'],now)],
                    'trips':[dict(public_state(t,now,lrs.get(t['lr'],{}).get('eligible',False)),
                                  route=lrs.get(t['lr'],{})) for t in reversed(list(trips.values()))]}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, 'Tracking storage or ledger unavailable; no location is assumed.')

    @api.post('/api/tracking/setup')
    def setup(request: Request):
        admin(request)
        try:
            service, sheet_id = storage()
            if load(service,sheet_id) is not None:
                return {'ready':True,'created':False}
            tab_id=uuid.uuid4().int%2000000000+1
            service.spreadsheets().batchUpdate(spreadsheetId=sheet_id,body={'requests':[
                {'addSheet':{'properties':{'sheetId':tab_id,'title':SHEET,'gridProperties':{'rowCount':1000,'columnCount':9,'frozenRowCount':1}}}},
                {'updateCells':{'start':{'sheetId':tab_id,'rowIndex':0,'columnIndex':0},'rows':[{'values':[{'userEnteredValue':{'stringValue':h}} for h in HEADERS]}],'fields':'userEnteredValue'}}]}).execute()
            return {'ready':True,'created':True}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, 'Tracking setup could not be verified; refresh before retrying.')

    @api.post('/api/tracking/trips')
    def create(req: CreateTrip, request: Request):
        admin(request)
        try:
            service, sheet_id=storage(); trips=require_storage(service,sheet_id); lrs=ledger(service); now=now_utc()
            lr=canonical_lr(req.lr_number)
            if not lr or not lrs.get(lr,{}).get('eligible'):
                raise HTTPException(409,'Choose an active in-transit LR.')
            if current_trip(trips,lr,now):
                raise HTTPException(409,'An active link already exists. Revoke that link before issuing another.')
            if sum(not t['stopped'] and not expired(t,now) and lrs.get(t['lr'],{}).get('eligible',False) for t in trips.values())>=ACTIVE_LIMIT:
                raise HTTPException(409,'Pilot allows at most five active trips.')
            tid=uuid.uuid4().hex; token=secret_serializer().dumps({'id':tid,'nonce':secrets.token_urlsafe(32)})
            expires=stamp(now+LIFE)
            append_event(service,sheet_id,[tid,lr,'create',stamp(now),token_hash(token),expires,'','',''])
            # URL fragment keeps the credential out of HTTP logs and referrers.
            return {'id':tid,'lr':lr,'expires':expires,'token':token}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503,'Could not issue tracking link; refresh before retrying.')

    @api.post('/api/tracking/trips/{trip_id}/stop')
    def stop(trip_id: str, request: Request):
        admin(request)
        try:
            service,sheet_id=storage(); trips=require_storage(service,sheet_id); t=trips.get(trip_id)
            if not t:
                raise HTTPException(404,'Trip not found.')
            if not t['stopped']:
                append_event(service,sheet_id,[trip_id,t['lr'],'revoke',stamp(now_utc()),'','','','',''])
            return {'status':'Stopped'}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503,'Could not verify stop; refresh and retry.')

    @api.post('/api/tracking/driver')
    def driver(event: DriverEvent):
        serializer=require_enabled()
        try:
            claims=serializer.loads(event.token,max_age=int(LIFE.total_seconds())+1)
            tid=claims['id']
            if not isinstance(tid,str) or len(tid)!=32:
                raise ValueError('invalid trip')
        except (BadSignature,ValueError,TypeError,KeyError):
            raise HTTPException(403,'Invalid or expired tracking link.')
        if event.action not in ('info','consent','point','stop'):
            raise HTTPException(400,'Unknown tracking action.')
        try:
            service,sheet_id=storage(); trips=require_storage(service,sheet_id); t=trips.get(tid); now=now_utc()
            if not t or not hmac.compare_digest(t['digest'],token_hash(event.token)):
                raise HTTPException(403,'Invalid or expired tracking link.')
            # Stop is honored even when the LR is closed or the ledger is unavailable.
            if event.action=='stop':
                if not t['stopped']:
                    append_event(service,sheet_id,[tid,t['lr'],'stop',stamp(now),'','','','',''])
                return {'status':'Stopped'}
            if t['stopped'] or expired(t,now) or current_trip(trips,t['lr'],now) is not t:
                raise HTTPException(410,'This trip link is closed or expired.')
            if not ledger(service).get(t['lr'],{}).get('eligible'):
                append_event(service,sheet_id,[tid,t['lr'],'revoke',stamp(now),'','','','',''])
                raise HTTPException(410,'LR is no longer active and in transit. Tracking has ended.')
            if event.action=='info':
                return {'lr':t['lr'],'expires':t['expires'],'status':'Ready for consent'}
            if event.action=='consent':
                if not t['consent']:
                    append_event(service,sheet_id,[tid,t['lr'],'consent',stamp(now),'','','','',''])
                return {'status':'Consented'}
            if not t['consent']:
                raise HTTPException(403,'Driver must explicitly consent before sharing GPS.')
            xyz=(event.latitude,event.longitude,event.accuracy)
            if any(v is None or not math.isfinite(v) for v in xyz) or not(-90<=xyz[0]<=90 and -180<=xyz[1]<=180 and 0<=xyz[2]<=10000):
                raise HTTPException(400,'Invalid GPS fix.')
            if t['points'] and now-parse_time(t['points'][-1]['time'])<MIN_GAP:
                return {'status':'Wait','accepted':False}
            append_event(service,sheet_id,[tid,t['lr'],'point',stamp(now),'','',*xyz])
            return {'status':'Sharing','accepted':True}
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503,'Tracking unavailable. No location has been verified.')

    return api
