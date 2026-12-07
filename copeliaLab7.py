import cv2
import math
import argparse

import numpy as np
import socket
import select

from coppeliasim_zmqremoteapi_client import RemoteAPIClient

parser = argparse.ArgumentParser()
parser.add_argument('--color', default='red', choices=['red', 'green', 'blue', 'yellow'])
args = parser.parse_args()

clnt = RemoteAPIClient()
sim = clnt.require("sim")
sim.setStepping(True)

connectionLost = False
curentBytesInfo = 1
willContinue = 1

COLOR_PRESETS = {
    'red':    [((0, 120, 70), (10, 255, 255)), ((170, 120, 70), (179, 255, 255))],
    'green':  [((40, 80, 60), (85, 255, 255))],
    'blue':   [((100, 120, 60), (130, 255, 255))],
    'yellow': [((20, 120, 80), (35, 255, 255))],
}
COLOR_BY_CODE = {10: 'red', 11: 'green', 12: 'blue', 13: 'yellow'}
color = args.color

V_MAX = 2.0           
KP_DRIVE = 4.0        
KD_DRIVE = 0.3
KP_CENTER = 3.0       
TURN_MAX = 2.0
TURN_MIN = 0.4        
SEARCH_TURN = 1.0     

CENTER_TOL = 0.05     
RECENTER_TOL = 0.35   
MIN_AREA_FRAC = 0.000
SLOW_AREA_FRAC = 0.04 
STOP_AREA_FRAC = 0.12 
LOST_FRAMES = 8       

SEARCH, CENTER, APPROACH, DONE, NOT_FOUND = 'SEARCH', 'CENTER', 'APPROACH', 'DONE', 'NOT_FOUND'

dt = sim.getSimulationTimeStep()

def robotInit():
    robot = sim.getObject('/RobotnikSummitXL')
    front_left_wheel = sim.getObject('/RobotnikSummitXL/front_left_wheel')
    back_left_wheel = sim.getObject('/RobotnikSummitXL/back_left_wheel')
    front_right_wheel = sim.getObject('/RobotnikSummitXL/front_right_wheel')
    back_right_wheel = sim.getObject('/RobotnikSummitXL/back_right_wheel')
    cam = sim.getObject('/RobotnikSummitXL/visionSensor')
    return robot, front_left_wheel, back_left_wheel, front_right_wheel, back_right_wheel, cam

robot, front_left_wheel, back_left_wheel, front_right_wheel, back_right_wheel, cam = robotInit()

def setWheels(vL, vR):
    sim.setJointTargetVelocity(front_left_wheel, vL)
    sim.setJointTargetVelocity(back_left_wheel, vL)
    sim.setJointTargetVelocity(front_right_wheel, -vR)
    sim.setJointTargetVelocity(back_right_wheel, -vR)

def revokeConnection():
    client.close()
    setWheels(0, 0)
    sim.stopSimulation()
    cv2.destroyAllWindows()

def getHeading():
    m = sim.getObjectMatrix(robot, -1)
    return math.atan2(m[4], m[0])


def wrapAngle(a):
    return (a + math.pi) % (2 * math.pi) - math.pi

def clamp(x, lim):
    return max(-lim, min(lim, x))

def getColorMask(frame, ranges):
    hsv = cv2.cvtColor(cv2.GaussianBlur(frame, (5, 5), 0), cv2.COLOR_BGR2HSV)
    mask = np.zeros(hsv.shape[:2], np.uint8)
    for lo, hi in ranges:
        mask |= cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
    kernel = np.ones((5, 5), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    return mask

def findTarget(mask, minArea):
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    m = cv2.moments(c)
    if m['m00'] < minArea:
        return None
    return m['m10'] / m['m00'], m['m01'] / m['m00'], m['m00'], c

def drawOverlay(frame, target, state, info):
    H, W = frame.shape[:2]
    cv2.line(frame, (W // 2, 0), (W // 2, H), (255, 255, 255), 1)
    for k in (1 - CENTER_TOL, 1 + CENTER_TOL):
        x = int(W / 2 * k)
        cv2.line(frame, (x, 0), (x, H), (120, 120, 120), 1)
    if target is not None:
        cx, cy, _, c = target
        cv2.drawContours(frame, [c], -1, (0, 255, 0), 2)
        cv2.circle(frame, (int(cx), int(cy)), 7, (97, 46, 176), -1)
    cv2.putText(frame, f'{state} [{color}]', (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
    cv2.putText(frame, info, (8, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)

def resetSearch():
    global state, turned, lost
    state, turned, lost = SEARCH, 0.0, 0


client = socket.socket()
client.connect(("127.0.0.1", 13000))
sim.startSimulation()

state = SEARCH
turned = 0.0
lost = 0
lastSide = 1
prevEn = 0.0
prevHeading = getHeading()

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
            code = controlNow[0]
            if code in COLOR_BY_CODE:
                color = COLOR_BY_CODE[code]
                resetSearch()
            else:
                willContinue = code
        else:
            break

    if connectionLost:
        break

    frame_complete = frame
    H, W = frame_complete.shape[:2]
    half = W / 2
    frameArea = W * H

    mask = getColorMask(frame_complete, COLOR_PRESETS[color])
    target = findTarget(mask, MIN_AREA_FRAC * frameArea)

    heading = getHeading()
    dHeading = wrapAngle(heading - prevHeading)
    prevHeading = heading

    en = areaFrac = 0.0
    if target is not None:
        en = (target[0] - half) / half
        areaFrac = target[2] / frameArea
        lastSide = 1 if en >= 0 else -1
        lost = 0
    else:
        lost += 1

    vL = vR = 0.0

    if willContinue == 0:
        pass

    elif state == SEARCH:
        if target is not None:
            state = CENTER
        else:
            turned += abs(dHeading)
            if turned >= 2 * math.pi:
                state = NOT_FOUND
            else:
                vL, vR = SEARCH_TURN * lastSide, -SEARCH_TURN * lastSide

    elif state == CENTER:
        if lost > LOST_FRAMES:
            resetSearch()
        elif target is not None:
            if abs(en) < CENTER_TOL:
                state = APPROACH
                prevEn = en
            else:
                u = clamp(KP_CENTER * en, TURN_MAX)
                u = math.copysign(max(abs(u), TURN_MIN), u)
                vL, vR = u, -u

    elif state == APPROACH:
        if lost > LOST_FRAMES:
            resetSearch()
        elif target is not None:
            if areaFrac >= STOP_AREA_FRAC:
                state = DONE
            elif abs(en) > RECENTER_TOL:
                state = CENTER
            else:
                den = (en - prevEn) / dt
                prevEn = en
                u = KP_DRIVE * en + KD_DRIVE * den
                slow = 1.0
                if areaFrac > SLOW_AREA_FRAC:
                    slow = max(0.25, (STOP_AREA_FRAC - areaFrac) / (STOP_AREA_FRAC - SLOW_AREA_FRAC))
                v = V_MAX * slow * (1 - 0.5 * abs(en))
                vL, vR = v + u, v - u
        else:
            vL = vR = 0.3 * V_MAX
            
    print(state, f'en={en:+.2f} area={areaFrac*100:.2f}% lost={lost} vL={vL:.2f} vR={vR:.2f}')
    setWheels(vL, vR)

    drawOverlay(frame_complete, target, state, f'en={en:+.2f} area={areaFrac * 100:.1f}% vL={vL:.2f} vR={vR:.2f}')

    cv2.imshow("frame", frame_complete)
    cv2.imshow("mask", mask)
    cv2.waitKey(1)

    result, imgencode = cv2.imencode(".jpg", frame_complete)
    frame_bytes = imgencode.tobytes()
    frame_size = len(frame_bytes)
    size_bytes = frame_size.to_bytes(4, byteorder="big")
    try:
        client.sendall(size_bytes)
        client.sendall(frame_bytes)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        connectionLost = True

if not connectionLost:
    endByte = 0
    client.sendall(endByte.to_bytes(4, byteorder="big"))
    revokeConnection()
else:
    revokeConnection()
