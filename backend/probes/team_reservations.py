"""Run one reservation transaction as the authenticated SSH user."""
import errno
import fcntl
import json
import os
import pwd
import re
import stat
import sys
import time
import uuid

BOARD = 'reservations.json'
LOCK = '.reservations.lock'
MAX_BYTES = 1024 * 1024
MAX_ITEMS = 256
KEEP_SECONDS = 120
ID = re.compile(r'[0-9a-f]{32}')
GPU = re.compile(r'GPU-[0-9a-fA-F-]{8,64}')


class BoardError(ValueError):
    pass


def open_file(directory, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise BoardError('invalid_board')
    return fd


def read_board(directory):
    try:
        fd = open_file(directory, BOARD, os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as file:
        payload = file.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise BoardError('invalid_board')
    try:
        board = json.loads(payload)
        items = board['items']
        if (board['version'] != 1 or not ID.fullmatch(board['id'])
                or type(board['seq']) is not int or not 0 <= board['seq'] < 2**53-1
                or not isinstance(items, list) or len(items) > MAX_ITEMS):
            raise ValueError
        previous = 0
        ids = set()
        for item in items:
            if (not ID.fullmatch(item['id']) or item['id'] in ids
                    or not isinstance(item['owner'], str) or not 0 < len(item['owner']) <= 128
                    or not isinstance(item['devices'], dict) or not 0 < len(item['devices']) <= 64
                    or not all(GPU.fullmatch(key) and re.fullmatch(r'[0-9]{1,8}', label)
                               for key, label in item['devices'].items())
                    or not all(type(item[key]) in (float, int) and 0 < item[key] < 10**10
                               for key in ('start_at', 'end_at', 'created_at'))
                    or item['start_at'] >= item['end_at']
                    or type(item['seq']) is not int or not previous < item['seq'] <= board['seq']):
                raise ValueError
            previous = item['seq']
            ids.add(item['id'])
        return board
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise BoardError('invalid_board') from None


def write_board(directory, board):
    data = json.dumps(board, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    if len(data) > MAX_BYTES:
        raise BoardError('full')
    name = f'.reservations-{uuid.uuid4().hex}.tmp'
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, 'wb') as file:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), 0o666)
            os.fsync(file.fileno())
        os.replace(name, BOARD, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass


def lock_board(directory, create):
    if create:
        try:
            fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666, dir_fd=directory)
        except FileExistsError:
            pass
        else:
            try:
                os.fchmod(fd, 0o666)
                return fd
            except BaseException:
                os.close(fd)
                raise
    return open_file(directory, LOCK, os.O_RDWR)


def board_result(board, owner, now):
    if board is None:
        return {'status': 'disabled'}
    return {'status': 'ready', 'board_id': board['id'], 'seq': board['seq'], 'server_time': now,
            'owner': owner, 'items': [item for item in board['items'] if item['end_at'] > now-KEEP_SECONDS]}


def transact(request):
    path, action = request['path'], request['action']
    owner = pwd.getpwuid(os.geteuid()).pw_name
    if action == 'enable':
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        else:
            # The public parent does not grant permissions on this directory.
            created = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(created, 0o777)
            finally:
                os.close(created)
    try:
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        if action == 'read':
            return {'status': 'disabled'}
        raise
    try:
        if action == 'read':
            return board_result(read_board(directory), owner, time.time())
        try:
            lock = lock_board(directory, action == 'enable')
        except FileNotFoundError:
            raise BoardError('disabled') from None
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            now = time.time()
            board = read_board(directory)
            if action == 'enable':
                if board is None:
                    board = {'version': 1, 'id': uuid.uuid4().hex, 'seq': 0, 'items': []}
                    write_board(directory, board)
                return board_result(board, owner, now)
            if board is None or board['id'] != request['board_id']:
                raise BoardError('board_changed')

            booking = request['booking']
            start = booking['start_at']
            end = booking['end_at']
            devices = booking['devices']
            for item in board['items']:
                if item['id'] == booking['id']:
                    if (item['owner'], item['devices'], item['end_at']) == (owner, devices, end) and (
                            start is None or item['start_at'] == start):
                        return board_result(board, owner, now)
                    raise BoardError('request_conflict')
            start = now if start is None else start
            if end <= max(now, start) or start < now-60:
                raise BoardError('invalid_time')
            items = [item for item in board['items'] if item['end_at'] > now-KEEP_SECONDS]
            if any(item['start_at'] < end and start < item['end_at']
                   and devices.keys() & item['devices'].keys() for item in items):
                raise BoardError('conflict')
            if len(items) >= MAX_ITEMS:
                raise BoardError('full')
            board['seq'] += 1
            board['items'] = [*items, dict(booking, owner=owner, start_at=start, created_at=now, seq=board['seq'])]
            write_board(directory, board)
            return board_result(board, owner, now)
        finally:
            os.close(lock)
    finally:
        os.close(directory)


def main(request):
    try:
        return transact(request)
    except BoardError as exc:
        return {'status': str(exc)}
    except PermissionError:
        return {'status': 'permission'}
    except OSError as exc:
        return {'status': 'invalid_path' if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP) else 'unavailable'}


if __name__ == '__main__':
    print('IWB_TEAM:' + json.dumps(main(json.load(sys.stdin)), ensure_ascii=True))
