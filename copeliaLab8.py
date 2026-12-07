import cv2
import math

import numpy as np
import socket
import select

from coppeliasim_zmqremoteapi_client import RemoteAPIClient

clnt = RemoteAPIClient()
sim = clnt.require("sim")
sim.setStepping(True)

connectionLost = False
curentBytesInfo = 1
willContinue = 1

SENSOR_IDX = [0, 1, 3, 4, 6, 7]
L90, L50, F_L, F_R, R50, R90 = range(6)

MAX_RANGE = 1.0
V_MAX = 2.0
TURN_SPEED = 1.2
KP_WALL = 4.0
KD_WALL = 0.3
CORR_MAX = 1.5
WALL_TARGET = 0.35
FRONT_STOP = 0.40 
FRONT_CLEAR = 0.55
RIGHT_OPEN = 0.80
ARC_RATIO = 0.5
COLLISION_DIST = 0.06
GOAL_RADIUS = 0.4

GREEN_LO = np.array([40, 80, 60], np.uint8)
GREEN_HI = np.array([85, 255, 255], np.uint8)
GREEN_STOP_FRAC = 0.12

FOLLOW, TURN_LEFT, ARC_RIGHT, DONE = 'FOLLOW', 'TURN_LEFT', 'ARC_RIGHT', 'DONE'

dt = sim.getSimulationTimeStep()


def robotInit():
    robot = sim.getObject('/PioneerP3DX')
    left_motor = sim.getObject('/PioneerP3DX/leftMotor')
    right_motor = sim.getObject('/PioneerP3DX/rightMotor')
    cam = sim.getObject('/PioneerP3DX/visionSensor')
    sensors = [sim.getObject(f'/PioneerP3DX/ultrasonicSensor[{i}]') for i in SENSOR_IDX]
    goal = sim.getObject('/Goal', {'noError': True})
    return robot, left_motor, right_motor, cam, sensors, goal

robot, left_motor, right_motor, cam, sensors, goal = robotInit()

def setWheels(vL, vR):
    sim.setJointTargetVelocity(left_motor, vL)
    sim.setJointTargetVelocity(right_motor, vR)

def revokeConnection():
    client.close()
    setWheels(0, 0)
    sim.stopSimulation()
    cv2.destroyAllWindows()

def clamp(x, lim):
    return max(-lim, min(lim, x))

def readRanges():
    d = []
    for h in sensors:
        res, dist, *_ = sim.readProximitySensor(h)
        d.append(dist if res > 0 else MAX_RANGE)
    return d

def goalReached(pos):
    if goal == -1:
        return False
    g = sim.getObjectPosition(goal, -1)
    return math.dist(pos[:2], g[:2]) < GOAL_RADIUS

def greenFrac(frame):
    hsv = cv2.cvtColor(cv2.GaussianBlur(frame, (5, 5), 0), cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, GREEN_LO, GREEN_HI)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    return cv2.countNonZero(mask) / mask.size

def setState(newState):
    global state, turns
    if newState != state and newState in (TURN_LEFT, ARC_RIGHT):
        turns += 1
    state = newState

def printReport():
    print('\nresult')
    print(f'time: {simTime:.1f} с')
    print(f'length: {pathLen:.2f} m')
    print(f'turns: {turns}')
    print(f'crashes: {collisions}')


client = socket.socket()
client.connect(("127.0.0.1", 13000))
sim.startSimulation()

state = FOLLOW
prevErr = 0.0
prevPos = sim.getObjectPosition(robot, -1)
tStart = sim.getSimulationTime()

turns = 0
collisions = 0
inCollision = False
pathLen = 0.0
simTime = 0.0

while not connectionLost:
    sim.step()
    img, res = sim.getVisionSensorImg(cam)
    frame = cv2.flip(np.frombuffer(img, np.uint8).reshape(res[1], res[0], 3), 0)
    frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)

    while True:
        readable, _, _ = select.select([client], [], [], 0)
        if client in readable:
            controlNow = client.recv(curentBytesInfo)
            if len(controlNow) == 0:
                connectionLost = True
                break
            willContinue = controlNow[0]
        else:
            break

    if connectionLost:
        break

    d = readRanges()
    front = min(d[F_L], d[F_R])
    right = min(d[R90], d[R50] * math.sin(math.radians(50)))
    rightOpen = d[R90] > RIGHT_OPEN
    pos = sim.getObjectPosition(robot, -1)
    green = greenFrac(frame)

    if state != DONE:
        pathLen += math.dist(pos[:2], prevPos[:2])
        prevPos = pos
        hit = min(d) < COLLISION_DIST
        if hit and not inCollision:
            collisions += 1
        inCollision = hit
        simTime = sim.getSimulationTime() - tStart

    vL = vR = 0.0

    if willContinue == 0 or state == DONE:
        pass

    elif green >= GREEN_STOP_FRAC or goalReached(pos):
        setState(DONE)
        printReport()

    else:
        if state == TURN_LEFT:
            if front > FRONT_CLEAR:
                setState(FOLLOW)
        elif front < FRONT_STOP:
            setState(TURN_LEFT)
        elif rightOpen:
            setState(ARC_RIGHT)
        else:
            setState(FOLLOW)

        if state == TURN_LEFT:
            vL, vR = -TURN_SPEED, TURN_SPEED
            prevErr = 0.0
        elif state == ARC_RIGHT:
            vL, vR = V_MAX, V_MAX * ARC_RATIO
            prevErr = 0.0
        else:
            err = WALL_TARGET - right
            dErr = (err - prevErr) / dt
            prevErr = err
            u = clamp(KP_WALL * err + KD_WALL * dErr, CORR_MAX)
            slow = max(0.4, min(1.0, (front - FRONT_STOP) / 0.5))
            v = V_MAX * slow
            vL, vR = v - u, v + u

    setWheels(vL, vR)

    cv2.putText(frame, state, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
    cv2.putText(frame, f'L={d[L90]:.2f} F={front:.2f} R={d[R90]:.2f} green={green * 100:.1f}%', (8, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
    cv2.putText(frame, f't={simTime:.1f}s path={pathLen:.2f}m turns={turns} coll={collisions}', (8, 56), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)

    result, imgencode = cv2.imencode(".jpg", frame)
    frame_bytes = imgencode.tobytes()
    size_bytes = len(frame_bytes).to_bytes(4, byteorder="big")
    try:
        client.sendall(size_bytes)
        client.sendall(frame_bytes)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        connectionLost = True

if state != DONE:
    printReport()

if not connectionLost:
    endByte = 0
    client.sendall(endByte.to_bytes(4, byteorder="big"))
    revokeConnection()
else:
    revokeConnection()
