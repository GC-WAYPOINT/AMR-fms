#!/usr/bin/env python3
"""FR-A-07/FR-S-05 수동 확인: 격리 FMS API → 계산 경로 → 실제 C++ 로봇 1대.

기존 현장/브로커를 사용하지 않는다. 기본 점유 존 정책은 변경하지 않는다.
혼잡 비교는 입력 비용을 주입하는 기능 시험이며 학습 모델 성능 시험이 아니다.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import uuid

import httpx
import numpy as np
import paho.mqtt.client as mqtt
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common.schemas import Order, OrderNode, Pose  # noqa: E402


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(3)


def unused(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('127.0.0.1', port))
        except OSError:
            raise RuntimeError(f'포트 {port}가 사용 중입니다. 기존 프로세스는 종료하지 않습니다.') from None


class Session:
    def __init__(self, args):
        self.args = args
        self.root = args.data_root.resolve() / time.strftime('%Y%m%d-%H%M%S')
        self.root.mkdir(parents=True, exist_ok=False)
        self.processes, self.handles = [], []
        self.robot = None
        self.condition = threading.Condition()
        self.state = None
        self.states = []
        self.client = None
        self.http = httpx.Client(base_url=f'http://127.0.0.1:{args.http_port}', timeout=90, trust_env=False)
        self.results = []

    def launch(self, name, args, cwd=ROOT, env=None):
        log = (self.root/f'{name}.log').open('w', encoding='utf-8')
        self.handles.append(log)
        p = subprocess.Popen([str(a) for a in args], cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        self.processes.append(p)
        return p

    def request(self, method, path, **kwargs):
        r = self.http.request(method, path, **kwargs)
        r.raise_for_status()
        return r.json()

    def prepare(self):
        unused(self.args.http_port)
        unused(self.args.mqtt_port)
        binary = self.args.simulator/'build/bin/robot_client'
        if not binary.is_file():
            raise RuntimeError(f'시뮬레이터 빌드가 필요합니다: {binary}')
        config = self.root/'mosquitto.conf'
        config.write_text(f'listener {self.args.mqtt_port} 127.0.0.1\nallow_anonymous true\npersistence false\n')
        broker = self.launch('broker', ['mosquitto', '-c', config])
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1', self.args.mqtt_port), timeout=0.2):
                    break
            except OSError:
                if broker.poll() is not None:
                    raise RuntimeError('전용 브로커 시작 실패: broker.log 확인')
                time.sleep(0.1)
        env = dict(os.environ, FMS_MQTT_HOST='127.0.0.1', FMS_MQTT_PORT=str(self.args.mqtt_port),
                   FMS_MQTT_CLIENT_ID=f'roadmap-review-{os.getpid()}', FMS_DATA_ROOT=str(self.root/'fms-data'),
                   FMS_AUTH='0', FMS_PUBLIC_URL=f'http://127.0.0.1:{self.args.http_port}')
        server = self.launch('fms', [sys.executable, '-m', 'uvicorn', 'fms_server.main:app', '--host', '127.0.0.1',
                                     '--port', self.args.http_port], env=env)
        for _ in range(100):
            try:
                self.request('GET', '/health')
                break
            except httpx.HTTPError:
                if server.poll() is not None:
                    raise RuntimeError('전용 FMS 시작 실패: fms.log 확인')
                time.sleep(0.2)
        else:
            raise RuntimeError('FMS 응답 대기 시간 초과')

        grid = np.zeros((100, 140), dtype=np.uint8)
        grid[10:90, 10:130] = 255
        grid[30:70, 35:105] = 0
        self.image = Image.fromarray(grid)
        self.image.save(self.root/'grid.png')
        self.meta = {'image': 'grid.png', 'resolution': 0.1, 'origin_x': -3, 'origin_y': -2,
                     'width_px': 140, 'height_px': 100}
        self.map_path = self.root/'fms_map.json'
        self.map_path.write_text(json.dumps(self.meta))
        self.request('POST', '/api/v1/sites', json={'site_id': 'roadmap-review', 'name': '로드맵 기능 확인'})
        uploaded = self.request('POST', '/api/v1/sites/roadmap-review/maps', data={'name': '두 경로 시험 맵', 'activate': 'true'},
                                files=[('files', ('fms_map.json', json.dumps(self.meta).encode(), 'application/json')),
                                       ('files', ('grid.png', (self.root/'grid.png').read_bytes(), 'image/png'))])
        mid, self.version = uploaded['map_id'], uploaded['version']
        self.base = f'/api/v1/sites/roadmap-review/maps/{mid}/roadmap'
        for name, x in [('START', -0.95), ('GOAL', 9.05)]:
            self.request('POST', '/api/v1/sites/roadmap-review/locations',
                         json={'name': name, 'map_id': mid, 'x': x, 'y': 3.05, 'theta': 0, 'type': 'waypoint'})
        self.graph = self.request('POST', self.base+'/generate', json={'map_version': self.version, 'robot_width': 0.5})
        self.request('PUT', self.base, json=self.graph)
        (self.root/'roadmap.json').write_text(json.dumps(self.graph, ensure_ascii=False, indent=2), encoding='utf-8')
        self.plans = {}
        body = {'map_version': self.version, 'start': 'START', 'goal': 'GOAL'}
        self.plans['1'] = self.request('POST', self.base+'/plan', json=body)
        pairs = {frozenset(p) for p in zip(self.plans['1']['path'], self.plans['1']['path'][1:])}
        # 양 끝 진입부를 제외한 기본 경로 중간에 비용을 주입한다. 실제 AI 추론이 아님을 명시한다.
        selected = [e for e in self.graph['edges'] if frozenset((e['from_node'], e['to_node'])) in pairs]
        middle = selected[len(selected)//2]['edge_id']
        self.plans['2'] = self.request('POST', self.base+'/plan', json={**body, 'edge_delays': {middle: 120}})
        if self.plans['1']['path'] == self.plans['2']['path']:
            raise RuntimeError('우회 비교 경로가 만들어지지 않았습니다.')
        self.draw()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f'roadmap-review-tool-{os.getpid()}')
        self.client.on_message = self.on_message
        self.client.on_connect = lambda client, *_: client.subscribe('fms/v1/ROADMAP-001/state')
        self.client.connect('127.0.0.1', self.args.mqtt_port)
        self.client.loop_start()
        if self.args.viewer:
            interpreter = os.environ.get('SIM_PYTHON') or str(self.args.simulator/'.venv/bin/python')
            if not Path(interpreter).is_file():
                raise RuntimeError('뷰어 Python이 없습니다. SIM_PYTHON에 PySide6 환경의 Python을 지정하세요.')
            self.launch('viewer', [interpreter, self.args.simulator/'viewer/tools/fleet_monitor_qt.py', self.map_path,
                                   '--host', '127.0.0.1', '--port', self.args.mqtt_port, '--fms', ''],
                        cwd=self.args.simulator/'viewer')
        print(f'준비 완료: http://localhost:{self.args.http_port}/docs', flush=True)
        print(f'그래프·경로 그림: {self.root / "routes.png"}', flush=True)
        print(f'노드 {len(self.graph["nodes"])}개 / 엣지 {len(self.graph["edges"])}개. 혼잡 비용은 시험용 입력입니다.', flush=True)

    def draw(self):
        image = self.image.convert('RGB').resize((840, 600))
        draw = ImageDraw.Draw(image)
        nodes = {n['node_id']: n for n in self.graph['nodes']}
        def xy(n):
            return ((n['x']+3)*60, (n['y']+2)*60)
        for e in self.graph['edges']:
            draw.line([xy(nodes[e['from_node']]), xy(nodes[e['to_node']])], fill='#aaaaff', width=2)
        for key, color in [('1', '#0077dd'), ('2', '#ef8800')]:
            draw.line([xy(n) for n in self.plans[key]['positions']], fill=color, width=4)
        draw.text((10, 10), '1: baseline BLUE / 2: injected delay ORANGE', fill='white')
        image.save(self.root/'routes.png')

    def on_message(self, _client, _userdata, msg):
        state = json.loads(msg.payload)
        with self.condition:
            self.state = state
            self.states.append({k: state.get(k) for k in
                                ('timestamp', 'state', 'order_id', 'last_node_id', 'pose', 'errors')})
            self.condition.notify_all()

    def run(self, key):
        stop(self.robot)
        spawned_at = time.time()
        with self.condition:
            self.state, self.states = None, []
        positions = self.plans[key]['positions']
        a, b = positions[:2]
        theta = math.atan2(b['y']-a['y'], b['x']-a['x'])
        self.robot = self.launch(f'robot-{key}-{len(self.results)}', [self.args.simulator/'build/bin/robot_client',
                  '--id', 'ROADMAP-001', '--host', '127.0.0.1', '--port', self.args.mqtt_port,
                  '--map', self.map_path, '--x', a['x'], '--y', a['y'], '--theta', theta,
                  '--speed-noise', 0, '--loc-noise-xy', 0, '--loc-noise-theta', 0, '--loc-dropout', 0,
                  '--max-velocity', 1.2, '--seed', 42])
        with self.condition:
            if not self.condition.wait_for(lambda: self.state is not None and self.state.get('timestamp', 0) >= spawned_at,
                                           timeout=12):
                raise RuntimeError('로봇 상태가 수신되지 않았습니다. robot 로그를 확인하세요.')
        oid = f'roadmap-{uuid.uuid4().hex[:8]}'
        nodes = []
        for i, p in enumerate(positions[1:]):
            nxt = positions[min(i+2, len(positions)-1)]
            heading = math.atan2(nxt['y']-p['y'], nxt['x']-p['x']) if p != nxt else theta
            nodes.append(OrderNode(node_id=f'{oid}-{i}', sequence_id=i, released=True,
                                   position=Pose(x=p['x'], y=p['y'], theta=heading)))
        order = Order(header_id=1, timestamp=time.time(), robot_id='ROADMAP-001', order_id=oid,
                      order_update_id=1, nodes=nodes)
        self.client.publish('fms/v1/ROADMAP-001/order', order.model_dump_json(), qos=1).wait_for_publish(5)
        print(f'{key}번 경로 주행 시작 ({len(nodes)}개 경유점)', flush=True)
        started, completed, errors = time.monotonic(), False, set()
        while time.monotonic()-started < self.args.timeout:
            with self.condition:
                self.condition.wait(0.2)
                state = self.state
            if self.robot.poll() is not None:
                raise RuntimeError('로봇 프로세스가 종료되었습니다.')
            if not state:
                continue
            for error in state.get('errors', []):
                if error.get('level') == 'FATAL':
                    errors.add(error.get('error_type', str(error)))
            # 완료 시 C++가 order_id를 비우므로 고유한 마지막 노드 ID와 IDLE로 확인한다.
            if state.get('last_node_id') == nodes[-1].node_id and state.get('state') == 'IDLE':
                completed = True
                break
            if errors:
                break
        final = self.state or {}
        pose = final.get('pose', {})
        goal = positions[-1]
        result = {'scenario': 'baseline' if key == '1' else 'injected-delay', 'completed': completed,
                  'elapsed_s': round(time.monotonic()-started, 2), 'nodes': len(nodes), 'fatal_errors': sorted(errors),
                  'goal_error_m': round(math.hypot(pose.get('x', 1e6)-goal['x'], pose.get('y', 1e6)-goal['y']), 3)}
        self.results.append(result)
        (self.root/'results.json').write_text(json.dumps(self.results, ensure_ascii=False, indent=2), encoding='utf-8')
        (self.root/f'states-{len(self.results)}.json').write_text(json.dumps(self.states), encoding='utf-8')
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return completed and not errors

    def close(self):
        for p in reversed(self.processes):
            stop(p)
        if self.client:
            self.client.disconnect()
            self.client.loop_stop()
        self.http.close()
        for handle in self.handles:
            handle.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--simulator', type=Path, default=ROOT.parent/'AMR-simulator')
    parser.add_argument('--data-root', type=Path, required=True)
    parser.add_argument('--http-port', type=int, default=8007)
    parser.add_argument('--mqtt-port', type=int, default=18887)
    parser.add_argument('--timeout', type=float, default=180)
    parser.add_argument('--viewer', action='store_true')
    parser.add_argument('--verify', action='store_true', help='기본/혼잡 두 경로를 자동 확인 후 종료')
    args = parser.parse_args()
    session = Session(args)
    try:
        session.prepare()
        if args.verify:
            outcomes = [session.run('1'), session.run('2')]
            return 0 if all(outcomes) else 1
        while True:
            key = input('\n1: 기본 경로 / 2: 혼잡 비용 우회 / q: 종료 > ').strip()
            if key == 'q':
                return 0
            if key in ('1', '2'):
                session.run(key)
    except KeyboardInterrupt:
        return 130
    finally:
        session.close()


if __name__ == '__main__':
    raise SystemExit(main())
