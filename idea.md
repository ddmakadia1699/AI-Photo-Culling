Here is the **MVP (Minimum Viable Product)** roadmap for your AI Culling App.

**Your Goal:** Build a desktop app that takes a folder of 1,000 photos and sorts them into "Keep" and "Reject" in under 5 minutes.

### **Phase 1: The Core Features (Code this Weekend)**

You only need **3 functionalities** to make this sellable to a photographer.

#### **1. The "Sharpness" Filter (Blur Detection)**

Photographers hate zooming in to check focus. Your code does it for them.

* **Logic:** Use the **Laplacian Variance** method in OpenCV. It calculates a score for "edge usage" in an image.
* **Threshold:** If Score < 100 (configurable) → Mark as "Reject (Blurry)".
* **Speed:** This is incredibly fast (milliseconds per image).

#### **2. The "Eye Blink" Detector**

Nothing ruins a group photo like one person blinking.

* **Logic:** Use a pre-trained library like `dlib` or `mediapipe` to detect facial landmarks.
* **Check:** Look at the "Eye Aspect Ratio" (EAR). If the vertical distance of the eye is too small compared to the horizontal width → Mark as "Blink".

#### **3. The "Duplicate" Grouper**

Photographers shoot "Burst Mode" (5 photos in 1 second). They only need the best one.

* **Logic:** Look at the **Timestamp** (EXIF data). If 5 photos were taken within 2 seconds of each other → Group them.
* **Selection:** Pick the one with the highest "Sharpness Score" and mark the others as "Hidden".

---

### **Phase 2: The Tech Stack (Python is King)**

Since you are a developer, here is exactly what you should use:

* **Language:** **Python 3.10+** (Best for image libraries).
* **GUI Framework:** **PyQt6** or **Tkinter**.
* *Why?* It’s faster to build than Electron for local file handling, and it runs natively on Windows/Mac.


* **Image Processing:** **OpenCV** (`cv2`).
* *For:* Resizing, Grayscale conversion, Blur detection.


* **AI/ML:** **MediaPipe** (by Google).
* *Why?* It is lightweight and runs on CPU. You don't want to force users to have expensive NVIDIA GPUs. Use it for Face Detection and Face Mesh (eyes).


* **File Handling:** **Pillow (PIL)**.
* *For:* Reading Metadata (Exif) and handling RAW files (CR2, ARW, NEF). *Note: You might need `rawpy` for faster RAW processing.*



---

### **Phase 3: The Workflow (How the App Works)**

1. **Drag & Drop:** User drags a folder of 500 images (JPEGs or RAWs).
2. **The "Pre-Pass":**
* The app generates tiny thumbnails (don't load full 50MB RAWs, just the embedded previews).
* *Tip:* Every RAW file has a JPEG preview embedded inside. Extract *that* using `exiftool` or `rawpy` to make your app fly.


3. **The Analysis Loop:**
* Run Blur Check.
* Run Face/Eye Check.
* Assign a "Star Rating" in the metadata (XMP file).
* 5 Stars = Sharp + Eyes Open.
* 0 Stars = Blurry/Closed Eyes.




4. **The Export:**
* User opens Lightroom → "Read Metadata from Files".
* **Boom.** All the bad photos are automatically filtered out in Lightroom.



### **Immediate Next Step**

Don't build the UI yet. Write a simple Python script `cull.py` that takes a folder path and prints:
`IMG_001.JPG: BLURRY`
`IMG_002.JPG: SHARP`

Once that script works on your own Sony ZV-E10 photos, you have a product. Want the code snippet for the **Blur Detection** to get started?