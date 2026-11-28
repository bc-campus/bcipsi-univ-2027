#!/usr/bin/env python3
"""Google Drive 원본 내려받기 — 서비스 계정 키는 환경변수로만 받는다.

보안 규칙(지시 ④)
  · 키 값은 파일·로그·커밋에 남기지 않는다. 키는 GOOGLE_SERVICE_ACCOUNT_JSON(JSON 문자열) 또는
    GOOGLE_APPLICATION_CREDENTIALS(파일 경로, GitHub Actions가 임시로 만든 경로)로만 받는다.
  · 이 스크립트는 키를 절대 print 하지 않고, 예외 메시지에서도 마스킹한다.
  · 실행 기록에는 파일 id·이름·크기·sha256·수정시각만 남긴다.

사용
  python3 scripts/fetch_drive.py --file-id <ID> --out work/source.xlsx [--expect-sha256 <HEX>]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

SCOPES = ['https://www.googleapis.com/auth/drive.readonly']


def build_service():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    raw = os.environ.get('GOOGLE_SERVICE_ACCOUNT_JSON')
    path = os.environ.get('GOOGLE_APPLICATION_CREDENTIALS')
    if raw:
        info = json.loads(raw)
        creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    elif path and os.path.exists(path):
        creds = service_account.Credentials.from_service_account_file(path, scopes=SCOPES)
    else:
        raise SystemExit('원본 내려받기: 서비스 계정 자격이 없습니다(GOOGLE_SERVICE_ACCOUNT_JSON).')
    return build('drive', 'v3', credentials=creds, cache_discovery=False)


def download(file_id, out_path):
    from googleapiclient.http import MediaIoBaseDownload
    svc = build_service()
    meta = svc.files().get(fileId=file_id, fields='id,name,size,modifiedTime,md5Checksum').execute()
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    req = svc.files().get_media(fileId=file_id, supportsAllDrives=True)
    h = hashlib.sha256()
    with open(out_path, 'wb') as f:
        dl = MediaIoBaseDownload(f, req)
        done = False
        while not done:
            _, done = dl.next_chunk()
    with open(out_path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return {'id': meta['id'], 'name': meta['name'], 'bytes': os.path.getsize(out_path),
            'sha256': h.hexdigest(), 'modified': meta.get('modifiedTime')}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--file-id', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--expect-sha256')
    ap.add_argument('--info-out')
    a = ap.parse_args()
    try:
        info = download(a.file_id, a.out)
    except SystemExit:
        raise
    except Exception as e:                      # 키·토큰이 메시지에 섞이지 않게 요약만 남긴다
        print('원본 내려받기 실패:', type(e).__name__, '(자격·권한·파일 id 확인)', file=sys.stderr)
        return 2
    if a.expect_sha256 and info['sha256'] != a.expect_sha256:
        print(f"원본 해시 불일치: {info['sha256'][:12]}… ≠ 기대 {a.expect_sha256[:12]}…", file=sys.stderr)
        return 2
    if a.info_out:
        os.makedirs(os.path.dirname(a.info_out) or '.', exist_ok=True)
        json.dump(info, open(a.info_out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('원본 내려받기 OK ' + json.dumps({k: info[k] for k in ('name', 'bytes', 'modified')}, ensure_ascii=False))
    print('sha256', info['sha256'])
    return 0


if __name__ == '__main__':
    sys.exit(main())
