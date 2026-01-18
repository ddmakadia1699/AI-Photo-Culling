# AI Photo Culling

An intelligent photo culling application that uses **AWS Rekognition** and **OpenCV** to automatically analyze and rate photos. Perfect for photographers who need to quickly sort through hundreds or thousands of images.

![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)
![AWS](https://img.shields.io/badge/AWS-Rekognition-orange.svg)
![License](https://img.shields.io/badge/License-MIT-green.svg)

## Features

- **Blur Detection** - Uses Laplacian Variance method to detect blurry/out-of-focus images
- **Blink Detection** - AWS Rekognition detects closed eyes in portraits
- **Face Analysis** - Detects faces and analyzes eye status, emotions, and quality
- **Duplicate Grouping** - Groups burst shots by EXIF timestamp and keeps the sharpest
- **Star Ratings** - Automatically assigns 0-5 star ratings based on analysis
- **XMP Sidecar Files** - Generates Lightroom-compatible XMP files with ratings and labels
- **RAW Support** - Processes CR2, CR3, NEF, ARW, RAF, DNG, and more
- **Auto-Organize** - Sorts photos into `_KEEP`, `_REVIEW`, and `_REJECT` folders
- **Excel Reports** - Generates detailed analysis reports

## Screenshot

The application features a modern dark-themed GUI built with PyQt6:

- Real-time progress tracking
- Color-coded results table
- Configurable thresholds
- One-click organization

## Installation

### 1. Clone the repository

```bash
git clone https://github.com/YOUR_USERNAME/AI-Photo-Culling.git
cd AI-Photo-Culling
```

### 2. Create a virtual environment (recommended)

```bash
python -m venv venv
venv\Scripts\activate  # Windows
# or
source venv/bin/activate  # macOS/Linux
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure AWS Credentials

The app uses AWS Rekognition for face/blink detection. Set up your credentials:

**Option A: Environment Variables**
```bash
export AWS_ACCESS_KEY_ID=your_access_key
export AWS_SECRET_ACCESS_KEY=your_secret_key
export AWS_DEFAULT_REGION=us-east-1
```

**Option B: AWS Credentials File**
Create `~/.aws/credentials`:
```ini
[default]
aws_access_key_id = your_access_key
aws_secret_access_key = your_secret_key
```

## Usage

### GUI Application

```bash
python gui.py
```

1. Click **Select Folder** to choose a folder with photos
2. Adjust settings (blur threshold, burst window)
3. Click **Start Analysis**
4. Review results and export/organize as needed

### Command Line

```bash
# Basic usage
python cull.py /path/to/photos

# With debug output
python cull.py /path/to/photos debug

# Custom blur threshold
python cull.py /path/to/photos 75.0
```

## Star Rating Logic

| Rating | Criteria |
|--------|----------|
| ★★★★★ (5) | Sharp + Eyes Open + Best in burst or unique |
| ★★★★☆ (4) | Sharp + Eyes Open + Duplicate (not best in burst) |
| ★★★☆☆ (3) | Sharp + No Face (landscape/object photo) |
| ★★☆☆☆ (2) | Sharp + Blink detected |
| ★☆☆☆☆ (1) | Blurry (regardless of other factors) |
| ☆☆☆☆☆ (0) | Error or processing failed |

## XMP Color Labels

- **Green** - 4-5 star photos (keep)
- **Blue** - Duplicates (not best in burst)
- **Yellow** - Blink detected
- **Red** - Blurry

## Configuration

Edit the `CONFIG` dictionary in `cull.py`:

```python
CONFIG = {
    'blur_threshold': 50.0,           # Below this = BLURRY
    'aws_region': 'us-east-1',        # Your AWS region
    'eyes_open_confidence': 80.0,     # Confidence threshold for eyes open
    'duplicate_time_threshold': 2.0,  # Seconds for burst grouping
    'generate_xmp': True,             # Generate XMP sidecar files
}
```

## Supported Formats

**Standard Images:**
- JPG, JPEG, PNG, BMP, TIFF, TIF

**RAW Formats (requires rawpy):**
- CR2, CR3 (Canon)
- NEF (Nikon)
- ARW (Sony)
- RAF (Fujifilm)
- DNG (Adobe)
- ORF (Olympus)
- RW2 (Panasonic)
- PEF (Pentax)
- SRW (Samsung)

## AWS Pricing

AWS Rekognition charges ~$0.001 per image for face detection. The app displays estimated costs before and after analysis.

| Images | Estimated Cost |
|--------|---------------|
| 100 | ~$0.10 |
| 1,000 | ~$1.00 |
| 10,000 | ~$10.00 |

## Project Structure

```
AI-Photo-Culling/
├── cull.py           # Core analysis engine
├── gui.py            # PyQt6 GUI application
├── requirements.txt  # Python dependencies
├── idea.md           # Project roadmap/notes
└── README.md         # This file
```

## Lightroom Integration

1. Run analysis on your photo folder
2. XMP sidecar files are automatically generated
3. In Lightroom: **Metadata → Read Metadata from Files**
4. Filter by star rating or color label to quickly find keepers

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This project is licensed under the MIT License - see the LICENSE file for details.

## Acknowledgments

- [AWS Rekognition](https://aws.amazon.com/rekognition/) for face/eye detection
- [OpenCV](https://opencv.org/) for blur detection
- [rawpy](https://github.com/letmaik/rawpy) for RAW file support
- [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) for the GUI framework
