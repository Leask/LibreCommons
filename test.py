import cv2

# 读取图片
image = cv2.imread("/Users/leask/Desktop/gr_colors2.png")  # 传入图片路径
for i in range(len(image)):
    for j in range(len(image)):
        print(i, j)

