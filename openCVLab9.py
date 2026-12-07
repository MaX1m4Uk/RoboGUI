import cv2

import numpy as np
import socket
import time
import select
import re

sourceType = 1
videoPath = r"C:\Users\max\Downloads\name.mp4"
leftPath = r"C:\Users\max\Downloads\im0.png"
rightPath = r"C:\Users\max\Downloads\im1.png"
calibPath = r"C:\Users\max\Downloads\calib.txt"

def readCalib(path):
    calib = open(path).read()
    focal = float(re.search(r"cam0=\[([\d.]+)", calib).group(1))
    offset = float(re.search(r"doffs=([\d.]+)", calib).group(1))
    base = float(re.search(r"baseline=([\d.]+)", calib).group(1)) / 1000
    nDisp = int(re.search(r"ndisp=(\d+)", calib).group(1))
    return focal, base, offset, nDisp

focalLength, baseline, doffs, ndisp = readCalib(calibPath)
print(f"f = {focalLength} px, b = {baseline} m, doffs = {doffs} px, ndisp = {ndisp}")

if sourceType == 0:
    cap = cv2.VideoCapture(videoPath)
elif sourceType == 1:
    leftImg = cv2.imread(leftPath)
    rightImg = cv2.imread(rightPath)

connectionLost = False
curentBytesInfo = 8
mode = 2
willContinue = 1
baseSize = 3
baseDenoise = 0
stereoAlgo = 1
numDispLevel = 0
blockSize = 5
showDistance = 1

stereo = None
lastStereoParams = None

sizeScale = [1.0, 0.75, 0.5, 0.25]

def getStereoPair():
    if sourceType == 0:
        ret, frame = cap.read()
        if not ret:
            return False, None, None
        half = frame.shape[1] // 2
        return True, frame[:, :half], frame[:, half:half * 2]
    elif sourceType == 1:
        if leftImg is None or rightImg is None:
            return False, None, None
        return True, leftImg.copy(), rightImg.copy()

def resizePicture(img, size):
    if size == 0:
        result = img
        return result
    elif size == 1:
        result = cv2.resize(img, None, fx=0.75, fy=0.75, interpolation=cv2.INTER_AREA)
        return result
    elif size == 2:
        result = cv2.resize(img, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
        return result
    elif size == 3:
        result = cv2.resize(img, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
        return result

def denoisePicture(img, value):
    if value == 0:
        result = img
        return result
    elif value == 1:
        result = cv2.GaussianBlur(img, (5, 5), 0)
        return result
    elif value == 2:
        result = cv2.medianBlur(img, 5)
        return result
    elif value == 3:
        result = cv2.bilateralFilter(img, 9, 75, 75)
        return result

def getDispLevel(level, size):
    if level == 0:
        result = int(np.ceil(ndisp * sizeScale[size] / 16))
        return max(1, result)
    else:
        result = level
        return result

def createStereo(algo, dispLevel, block):
    numDisp = max(1, dispLevel) * 16
    if block % 2 == 0:
        block += 1
    if algo == 0:
        block = max(5, block)
        result = cv2.StereoBM_create(numDisparities=numDisp, blockSize=block)
        return result
    elif algo == 1:
        block = max(3, block)
        result = cv2.StereoSGBM_create(
            minDisparity=0,
            numDisparities=numDisp,
            blockSize=block,
            P1=8 * block ** 2,
            P2=32 * block ** 2,
            disp12MaxDiff=1,
            uniquenessRatio=10,
            speckleWindowSize=100,
            speckleRange=2,
            mode=cv2.STEREO_SGBM_MODE_SGBM_3WAY,
        )
        return result

def picDisparity(left, right):
    leftGray = cv2.cvtColor(left, cv2.COLOR_BGR2GRAY)
    rightGray = cv2.cvtColor(right, cv2.COLOR_BGR2GRAY)
    disparity = stereo.compute(leftGray, rightGray)
    result = disparity.astype(np.float32) / 16.0
    return result

def picDepth(disparity, focal, base, offset):
    depth = np.zeros_like(disparity)
    mask = disparity > 0
    depth[mask] = (focal * base) / (disparity[mask] + offset)
    return depth, mask

def drawDisparity(disparity, dispLevel):
    numDisp = max(1, dispLevel) * 16
    result = np.clip(disparity / numDisp * 255.0, 0, 255).astype(np.uint8)
    return result

def drawDepth(depth, mask):
    if not mask.any():
        result = np.zeros((depth.shape[0], depth.shape[1], 3), np.uint8)
        return result
    minDepth, maxDepth = np.percentile(depth[mask], [2, 98])
    norm = np.clip((depth - minDepth) / (maxDepth - minDepth + 1e-6), 0, 1)
    gray = ((1.0 - norm) * 255).astype(np.uint8)
    result = cv2.applyColorMap(gray, cv2.COLORMAP_JET)
    result[~mask] = 0
    return result

def drawOverlay(left, right):
    leftGray = cv2.cvtColor(left, cv2.COLOR_BGR2GRAY)
    rightGray = cv2.cvtColor(right, cv2.COLOR_BGR2GRAY)
    result = cv2.merge([rightGray, rightGray, leftGray])
    return result

def drawDistance(img, depth, value):
    if value == 0:
        return img
    if len(img.shape) != 3:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    cy = depth.shape[0] // 2
    cx = depth.shape[1] // 2
    zone = depth[cy - 5:cy + 6, cx - 5:cx + 6]
    zone = zone[zone > 0]
    cv2.drawMarker(img, (cx, cy), (255, 255, 255), cv2.MARKER_CROSS, 20, 2)
    if zone.size > 0:
        text = f"Z: {np.median(zone):.2f} m"
    else:
        text = "Z: ---"
    cv2.putText(img, text, (cx + 12, cy - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    return img

def drawDepthRange(img, depth, mask):
    if not mask.any():
        return img
    if len(img.shape) != 3:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    minDepth, maxDepth = np.percentile(depth[mask], [2, 98])
    text = f"Range: {minDepth:.2f} - {maxDepth:.2f} m"
    cv2.putText(img, text, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    return img

def revokeConnection():
    client.close()
    if sourceType == 0:
        cap.release()
    cv2.destroyAllWindows()

client = socket.socket()
client.connect(("127.0.0.1", 13000))
fps = 5
frame_time = 1 / fps
while True:
    while True:
        readable, _, _ = select.select([client], [], [], 0)

        if client in readable:
            controlNow = client.recv(curentBytesInfo)

            if len(controlNow) == 0:
                connectionLost = True
                break
            elif len(controlNow) >= 1 and len(controlNow) < curentBytesInfo:
                while len(controlNow) < curentBytesInfo:
                    part = client.recv(curentBytesInfo - len(controlNow))
                    if not part:
                        connectionLost = True
                        break
                    else:
                        controlNow += part

            if connectionLost:
                break

            willContinue = controlNow[0]
            mode = controlNow[1]
            baseSize = controlNow[2]
            baseDenoise = controlNow[3]
            stereoAlgo = controlNow[4]
            numDispLevel = controlNow[5]
            blockSize = controlNow[6]
            showDistance = controlNow[7]
        else:
            break

    if connectionLost:
        break

    if willContinue == 0:
        break

    startTime = time.perf_counter()

    ret, left, right = getStereoPair()

    if not ret:
        break

    dispLevelNow = getDispLevel(numDispLevel, baseSize)
    stereoParams = (stereoAlgo, dispLevelNow, blockSize)
    if stereoParams != lastStereoParams:
        stereo = createStereo(stereoAlgo, dispLevelNow, blockSize)
        lastStereoParams = stereoParams

    left = resizePicture(left, baseSize)
    right = resizePicture(right, baseSize)
    left = denoisePicture(left, baseDenoise)
    right = denoisePicture(right, baseDenoise)

    focalNow = focalLength * sizeScale[baseSize]
    doffsNow = doffs * sizeScale[baseSize]

    disparity = picDisparity(left, right)
    depth, mask = picDepth(disparity, focalNow, baseline, doffsNow)

    if mode == 0:
        frame_complete = left
    elif mode == 1:
        frame_complete = drawDisparity(disparity, dispLevelNow)
    elif mode == 2:
        frame_complete = drawDepth(depth, mask)
        frame_complete = drawDepthRange(frame_complete, depth, mask)
    elif mode == 3:
        frame_complete = np.hstack([left, drawDepth(depth, mask)])
    elif mode == 4:
        frame_complete = drawOverlay(left, right)
    else:
        frame_complete = left

    frame_complete = drawDistance(frame_complete, depth, showDistance)

    result, imgencode = cv2.imencode(".jpg", frame_complete)

    frame_bytes = imgencode.tobytes()

    frame_size = len(frame_bytes)
    size_bytes = frame_size.to_bytes(4, byteorder="big")

    client.sendall(size_bytes)
    client.sendall(frame_bytes)

    endTime = time.perf_counter()
    elapsed = endTime - startTime
    print(elapsed)
    if elapsed > 0 and elapsed < frame_time:
        time.sleep(frame_time - elapsed)
    else:
        continue

if not connectionLost:
    endByte = 0
    client.sendall(endByte.to_bytes(4, byteorder="big"))
    revokeConnection()
else:
    revokeConnection()
