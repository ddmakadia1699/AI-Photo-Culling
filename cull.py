"""
AI Photo Culling - AWS Rekognition Edition
Analyzes photos for blur and face/blink detection using AWS Rekognition.
"""

import os
import sys
import cv2
import boto3
import tempfile
import io
from pathlib import Path
from datetime import datetime, timedelta
from PIL import Image
from PIL.ExifTags import TAGS
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

# RAW file support (optional - install with: pip install rawpy)
try:
    import rawpy
    RAW_SUPPORT = True
except ImportError:
    RAW_SUPPORT = False
    print("⚠️  rawpy not installed. RAW file support disabled. Install with: pip install rawpy")

# ============================================================
# CONFIGURATION
# ============================================================
CONFIG = {
    'blur_threshold': 50.0,           # Below this = BLURRY (local detection)
    'aws_region': 'us-east-1',        # Change to your AWS region
    'eyes_open_confidence': 80.0,     # AWS confidence threshold for eyes open
    'supported_extensions': {'.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif'},
    'raw_extensions': {'.cr2', '.cr3', '.nef', '.arw', '.raf', '.dng', '.orf', '.rw2', '.pef', '.srw'},
    'duplicate_time_threshold': 2.0,  # Seconds - photos within this window = same burst group
    'generate_xmp': True,             # Generate XMP sidecar files for Lightroom
}

# Initialize AWS Rekognition client
rekognition = boto3.client('rekognition', region_name=CONFIG['aws_region'])


# ============================================================
# RAW FILE SUPPORT
# ============================================================

def is_raw_file(file_path: str) -> bool:
    """Check if a file is a RAW image format."""
    return Path(file_path).suffix.lower() in CONFIG['raw_extensions']


def extract_raw_preview(raw_path: str, debug: bool = False) -> bytes:
    """
    Extract embedded JPEG preview from RAW file.
    This is MUCH faster than decoding the full RAW.
    
    Returns:
        JPEG bytes of the preview image, or None if extraction fails
    """
    if not RAW_SUPPORT:
        if debug:
            print(f"    [DEBUG] rawpy not available, cannot process RAW file")
        return None
    
    try:
        with rawpy.imread(raw_path) as raw:
            # Try to get embedded thumbnail/preview (fastest)
            try:
                thumb = raw.extract_thumb()
                if thumb.format == rawpy.ThumbFormat.JPEG:
                    if debug:
                        print(f"    [DEBUG] Extracted JPEG preview from RAW ({len(thumb.data)} bytes)")
                    return thumb.data
                elif thumb.format == rawpy.ThumbFormat.BITMAP:
                    # Convert bitmap to JPEG
                    img = Image.fromarray(thumb.data)
                    buffer = io.BytesIO()
                    img.save(buffer, format='JPEG', quality=90)
                    if debug:
                        print(f"    [DEBUG] Converted bitmap preview to JPEG ({buffer.tell()} bytes)")
                    return buffer.getvalue()
            except rawpy.LibRawNoThumbnailError:
                if debug:
                    print(f"    [DEBUG] No embedded thumbnail, will decode RAW")
            
            # Fallback: decode RAW and create preview (slower but works)
            rgb = raw.postprocess(
                use_camera_wb=True,
                half_size=True,  # Half resolution for speed
                no_auto_bright=False,
                output_bps=8
            )
            img = Image.fromarray(rgb)
            
            # Resize if too large (for faster processing)
            max_size = 2048
            if max(img.size) > max_size:
                ratio = max_size / max(img.size)
                new_size = (int(img.size[0] * ratio), int(img.size[1] * ratio))
                img = img.resize(new_size, Image.LANCZOS)
            
            buffer = io.BytesIO()
            img.save(buffer, format='JPEG', quality=90)
            if debug:
                print(f"    [DEBUG] Decoded RAW to JPEG preview ({buffer.tell()} bytes)")
            return buffer.getvalue()
            
    except Exception as e:
        if debug:
            print(f"    [DEBUG] RAW extraction error: {str(e)}")
        return None


def get_preview_for_analysis(image_path: str, debug: bool = False) -> tuple:
    """
    Get image data suitable for analysis.
    For RAW files, extracts preview. For regular images, returns path.
    
    Returns:
        tuple: (image_path_or_bytes, is_temp_file, original_path)
        - For regular images: (original_path, False, original_path)
        - For RAW files: (temp_jpeg_path, True, original_path) or (jpeg_bytes, False, original_path)
    """
    if is_raw_file(image_path):
        preview_bytes = extract_raw_preview(image_path, debug)
        if preview_bytes:
            # Create temp file for OpenCV (it needs a file path)
            temp_file = tempfile.NamedTemporaryFile(suffix='.jpg', delete=False)
            temp_file.write(preview_bytes)
            temp_file.close()
            return (temp_file.name, True, image_path)
        else:
            return (None, False, image_path)
    else:
        return (image_path, False, image_path)


# ============================================================
# EXIF TIMESTAMP EXTRACTION (Local - Pillow)
# ============================================================

def get_exif_timestamp(image_path: str) -> datetime:
    """
    Extract the DateTimeOriginal from EXIF metadata.
    Returns None if no timestamp found.
    """
    try:
        with Image.open(image_path) as img:
            exif_data = img._getexif()
            
            if exif_data is None:
                return None
            
            # Look for DateTimeOriginal (tag 36867) or DateTime (tag 306)
            for tag_id, value in exif_data.items():
                tag_name = TAGS.get(tag_id, tag_id)
                
                if tag_name == 'DateTimeOriginal':
                    # Format: "2024:01:15 14:30:45"
                    return datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
                    
            # Fallback to DateTime if DateTimeOriginal not found
            for tag_id, value in exif_data.items():
                tag_name = TAGS.get(tag_id, tag_id)
                
                if tag_name == 'DateTime':
                    return datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
                    
    except Exception as e:
        pass  # Return None if any error
    
    return None


# ============================================================
# DUPLICATE GROUPING (Local)
# ============================================================

def group_duplicates(image_results: list, time_threshold: float = None) -> list:
    """
    Group photos taken within time_threshold seconds of each other.
    Marks the sharpest in each group as KEEP, others as DUPLICATE.
    Photos not in any group are marked as UNIQUE.
    
    Args:
        image_results: List of dicts with 'filename', 'filepath', 'blur_score', 'timestamp'
        time_threshold: Seconds within which photos are considered duplicates
        
    Returns:
        Updated list with 'group_id' and 'duplicate_status' added
    """
    if time_threshold is None:
        time_threshold = CONFIG['duplicate_time_threshold']
    
    # Filter images with valid timestamps and sort by timestamp
    images_with_time = [r for r in image_results if r.get('timestamp') is not None]
    images_without_time = [r for r in image_results if r.get('timestamp') is None]
    
    # Mark images without timestamp as UNIQUE (can't group them)
    for img in images_without_time:
        img['group_id'] = None
        img['duplicate_status'] = 'NO_EXIF'
    
    if len(images_with_time) == 0:
        return image_results
    
    # Sort by timestamp
    images_with_time.sort(key=lambda x: x['timestamp'])
    
    # Group photos by time proximity
    groups = []
    current_group = [images_with_time[0]]
    
    for i in range(1, len(images_with_time)):
        current_img = images_with_time[i]
        prev_img = images_with_time[i - 1]
        
        time_diff = (current_img['timestamp'] - prev_img['timestamp']).total_seconds()
        
        if time_diff <= time_threshold:
            # Same burst group
            current_group.append(current_img)
        else:
            # New group - save current and start new
            groups.append(current_group)
            current_group = [current_img]
    
    # Don't forget the last group
    groups.append(current_group)
    
    # Process each group
    group_id = 0
    for group in groups:
        if len(group) == 1:
            # Single photo - not a duplicate, mark as UNIQUE
            group[0]['group_id'] = None
            group[0]['duplicate_status'] = 'UNIQUE'
        else:
            # Multiple photos - find the sharpest one
            group_id += 1
            
            # Sort by blur_score descending (higher = sharper)
            group.sort(key=lambda x: x.get('blur_score', 0), reverse=True)
            
            # Best one is KEEP, rest are DUPLICATE
            for idx, img in enumerate(group):
                img['group_id'] = group_id
                if idx == 0:
                    img['duplicate_status'] = 'KEEP'
                else:
                    img['duplicate_status'] = 'DUPLICATE'
    
    return image_results


# ============================================================
# BLUR DETECTION (Local - OpenCV)
# ============================================================

def calculate_blur_score(image_path: str) -> float:
    """
    Calculate blur score using Laplacian Variance method.
    Higher score = sharper image, Lower score = blurrier image.
    """
    image = cv2.imread(image_path)
    if image is None:
        return -1
    
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    laplacian = cv2.Laplacian(gray, cv2.CV_64F)
    score = laplacian.var()
    
    return score


# ============================================================
# AWS REKOGNITION FACE/BLINK DETECTION
# ============================================================

def detect_faces_aws(image_path: str, debug: bool = False) -> dict:
    """
    Detect faces and check for closed eyes using AWS Rekognition.
    
    Returns:
        dict with face detection results
    """
    result = {
        'num_faces': 0,
        'num_blinks': 0,
        'eye_status': 'NO FACE',
        'faces_details': [],
        'aws_quality': None
    }
    
    try:
        # Read image as bytes
        with open(image_path, 'rb') as image_file:
            image_bytes = image_file.read()
        
        if debug:
            print(f"    [DEBUG] Calling AWS Rekognition...")
        
        # Call AWS Rekognition
        response = rekognition.detect_faces(
            Image={'Bytes': image_bytes},
            Attributes=['ALL']  # Get all face attributes including eyes
        )
        
        faces = response.get('FaceDetails', [])
        result['num_faces'] = len(faces)
        
        if debug:
            print(f"    [DEBUG] AWS found {len(faces)} face(s)")
        
        if len(faces) == 0:
            return result
        
        num_blinks = 0
        faces_info = []
        
        for i, face in enumerate(faces):
            # Get eye open/closed status
            eyes_open = face.get('EyesOpen', {})
            eyes_open_value = eyes_open.get('Value', True)
            eyes_open_confidence = eyes_open.get('Confidence', 0)
            
            # Get face quality
            quality = face.get('Quality', {})
            sharpness = quality.get('Sharpness', 0)
            brightness = quality.get('Brightness', 0)
            
            # Get emotions (bonus info)
            emotions = face.get('Emotions', [])
            top_emotion = emotions[0]['Type'] if emotions else 'Unknown'
            
            face_info = {
                'face_num': i + 1,
                'eyes_open': eyes_open_value,
                'eyes_confidence': eyes_open_confidence,
                'sharpness': sharpness,
                'brightness': brightness,
                'emotion': top_emotion
            }
            faces_info.append(face_info)
            
            if debug:
                print(f"    [DEBUG] Face {i+1}: EyesOpen={eyes_open_value} ({eyes_open_confidence:.1f}%), Emotion={top_emotion}")
            
            # Check if eyes are closed (with confidence threshold)
            if not eyes_open_value and eyes_open_confidence >= CONFIG['eyes_open_confidence']:
                num_blinks += 1
                if debug:
                    print(f"    [DEBUG] Face {i+1}: BLINK DETECTED!")
        
        result['num_blinks'] = num_blinks
        result['faces_details'] = faces_info
        
        if num_blinks > 0:
            result['eye_status'] = 'BLINK'
        else:
            result['eye_status'] = 'OPEN'
        
        # Store average quality
        if faces_info:
            avg_sharpness = sum(f['sharpness'] for f in faces_info) / len(faces_info)
            avg_brightness = sum(f['brightness'] for f in faces_info) / len(faces_info)
            result['aws_quality'] = {
                'sharpness': avg_sharpness,
                'brightness': avg_brightness
            }
    
    except Exception as e:
        if debug:
            print(f"    [DEBUG] AWS Error: {str(e)}")
        result['eye_status'] = 'ERROR'
        result['error'] = str(e)
    
    return result


# ============================================================
# IMAGE ANALYSIS
# ============================================================

def analyze_image(image_path: str, debug: bool = False) -> dict:
    """
    Analyze a single image for blur (local) and faces/blinks (AWS).
    Also extracts EXIF timestamp for duplicate grouping.
    Supports both regular images and RAW files.
    """
    is_raw = is_raw_file(image_path)
    
    result = {
        'filename': Path(image_path).name,
        'filepath': image_path,
        'is_raw': is_raw,
        'blur_score': -1,
        'blur_status': 'ERROR',
        'num_faces': 0,
        'num_blinks': 0,
        'eye_status': 'ERROR',
        'aws_sharpness': 0,
        'aws_brightness': 0,
        'timestamp': None,
        'group_id': None,
        'duplicate_status': 'PENDING'
    }
    
    # Get preview for analysis (extracts from RAW if needed)
    preview_path, is_temp, original_path = get_preview_for_analysis(image_path, debug)
    
    if preview_path is None:
        if debug:
            print(f"    [DEBUG] Failed to get preview for analysis")
        result['blur_status'] = 'RAW_ERROR'
        result['eye_status'] = 'RAW_ERROR'
        return result
    
    try:
        # Extract EXIF timestamp (from original file for RAW)
        timestamp = get_exif_timestamp(image_path)
        result['timestamp'] = timestamp
        
        if debug:
            if timestamp:
                print(f"    [DEBUG] EXIF timestamp: {timestamp}")
            else:
                print(f"    [DEBUG] No EXIF timestamp found")
        
        # Local blur detection (on preview)
        blur_score = calculate_blur_score(preview_path)
        result['blur_score'] = blur_score
        
        if blur_score < 0:
            result['blur_status'] = 'ERROR'
        elif blur_score < CONFIG['blur_threshold']:
            result['blur_status'] = 'BLURRY'
        else:
            result['blur_status'] = 'SHARP'
        
        if debug:
            print(f"    [DEBUG] Local blur score: {blur_score:.2f} -> {result['blur_status']}")
        
        # AWS Rekognition face/blink detection (on preview)
        aws_result = detect_faces_aws(preview_path, debug)
        
        result['num_faces'] = aws_result['num_faces']
        result['num_blinks'] = aws_result['num_blinks']
        result['eye_status'] = aws_result['eye_status']
        
        if aws_result.get('aws_quality'):
            result['aws_sharpness'] = aws_result['aws_quality']['sharpness']
            result['aws_brightness'] = aws_result['aws_quality']['brightness']
    
    finally:
        # Clean up temp file if created
        if is_temp and preview_path and os.path.exists(preview_path):
            try:
                os.unlink(preview_path)
            except:
                pass
    
    return result


# ============================================================
# FOLDER ANALYSIS
# ============================================================

def analyze_folder(folder_path: str, debug: bool = False):
    """
    Analyze all images in a folder using AWS Rekognition.
    Includes duplicate grouping based on EXIF timestamps.
    Supports both regular images and RAW files.
    """
    import time
    
    print(f"\n{'='*70}")
    print(f"AI Photo Culling - AWS Rekognition Edition")
    print(f"{'='*70}")
    
    folder = Path(folder_path)
    if not folder.exists():
        print(f"Error: Folder '{folder_path}' does not exist!")
        return None
    
    # Find all image files (regular + RAW)
    all_extensions = CONFIG['supported_extensions'] | CONFIG['raw_extensions']
    image_files = [f for f in folder.iterdir() 
                   if f.suffix.lower() in all_extensions]
    
    # Count RAW vs regular
    raw_files = [f for f in image_files if f.suffix.lower() in CONFIG['raw_extensions']]
    regular_files = [f for f in image_files if f.suffix.lower() in CONFIG['supported_extensions']]
    
    if not image_files:
        print(f"No images found in '{folder_path}'")
        return None
    
    print(f"Folder: {folder_path}")
    print(f"Images found: {len(image_files)}")
    if raw_files:
        print(f"  - Regular (JPG/PNG/etc): {len(regular_files)}")
        print(f"  - RAW files: {len(raw_files)} {'✓' if RAW_SUPPORT else '⚠️ (rawpy not installed)'}")
    print(f"AWS Region: {CONFIG['aws_region']}")
    print(f"Blur threshold: {CONFIG['blur_threshold']}")
    print(f"Duplicate time threshold: {CONFIG['duplicate_time_threshold']}s")
    print(f"Debug mode: {'ON' if debug else 'OFF'}")
    print(f"{'='*70}")
    print(f"⚠️  AWS Cost Estimate: ~${len(image_files) * 0.001:.2f} for {len(image_files)} images")
    print(f"{'='*70}\n")
    
    # Counters
    stats = {
        'sharp_count': 0,
        'blurry_count': 0,
        'error_count': 0,
        'blink_count': 0,
        'open_count': 0,
        'no_face_count': 0,
        'duplicate_groups': 0,
        'duplicates_found': 0,
        'unique_count': 0,
        'no_exif_count': 0,
        'raw_count': len(raw_files),
        'regular_count': len(regular_files)
    }
    
    results = []
    total_start = time.time()
    
    print("Phase 1: Analyzing images (blur + face detection)...")
    print("-" * 70)
    
    for i, image_path in enumerate(sorted(image_files), 1):
        is_raw = image_path.suffix.lower() in CONFIG['raw_extensions']
        file_type = "RAW" if is_raw else "IMG"
        
        if debug:
            print(f"\n[{i}/{len(image_files)}] Processing ({file_type}): {image_path.name}")
        
        img_start = time.time()
        result = analyze_image(str(image_path), debug)
        img_time = time.time() - img_start
        
        results.append(result)
        
        # Update stats
        if result['blur_status'] == 'SHARP':
            stats['sharp_count'] += 1
        elif result['blur_status'] == 'BLURRY':
            stats['blurry_count'] += 1
        else:
            stats['error_count'] += 1
        
        if result['eye_status'] == 'OPEN':
            stats['open_count'] += 1
        elif result['eye_status'] == 'BLINK':
            stats['blink_count'] += 1
        elif result['eye_status'] == 'NO FACE':
            stats['no_face_count'] += 1
        
        # Print progress
        face_info = f"Faces: {result['num_faces']}" if result['num_faces'] > 0 else "No face"
        if result['num_blinks'] > 0:
            face_info += f", Blinks: {result['num_blinks']}"
        
        timestamp_str = result['timestamp'].strftime("%H:%M:%S") if result['timestamp'] else "No EXIF"
        
        print(f"[{i}/{len(image_files)}] [{file_type}] {result['filename']}: {result['blur_status']} ({result['blur_score']:.1f}) | {result['eye_status']} ({face_info}) | {timestamp_str} [{img_time*1000:.0f}ms]")
    
    # Phase 2: Duplicate Grouping
    print(f"\n{'-'*70}")
    print("Phase 2: Grouping duplicates by timestamp...")
    print("-" * 70)
    
    dup_start = time.time()
    results = group_duplicates(results)
    dup_time = time.time() - dup_start
    
    # Count duplicate stats
    group_ids = set()
    for r in results:
        if r['duplicate_status'] == 'KEEP':
            group_ids.add(r['group_id'])
        elif r['duplicate_status'] == 'DUPLICATE':
            stats['duplicates_found'] += 1
        elif r['duplicate_status'] == 'UNIQUE':
            stats['unique_count'] += 1
        elif r['duplicate_status'] == 'NO_EXIF':
            stats['no_exif_count'] += 1
    
    stats['duplicate_groups'] = len(group_ids)
    
    # Print duplicate grouping results
    print(f"Duplicate grouping completed in {dup_time*1000:.0f}ms")
    print(f"Found {stats['duplicate_groups']} burst groups with {stats['duplicates_found']} duplicates")
    
    # Show groups in debug mode
    if debug or stats['duplicate_groups'] > 0:
        print(f"\nBurst Groups Detected:")
        current_group = None
        for r in sorted(results, key=lambda x: (x['group_id'] or 0, x['timestamp'] or datetime.min)):
            if r['group_id'] is not None:
                if r['group_id'] != current_group:
                    current_group = r['group_id']
                    print(f"\n  Group {current_group}:")
                status_icon = "✓ KEEP" if r['duplicate_status'] == 'KEEP' else "✗ DUP "
                raw_tag = " [RAW]" if r.get('is_raw') else ""
                print(f"    {status_icon} {r['filename']}{raw_tag} (score: {r['blur_score']:.1f}, time: {r['timestamp'].strftime('%H:%M:%S')})")
    
    total_time = time.time() - total_start
    
    # Phase 3: Generate XMP Sidecar Files (if enabled)
    xmp_stats = None
    if CONFIG.get('generate_xmp', True):
        print(f"\n{'-'*70}")
        print("Phase 3: Generating XMP sidecar files for Lightroom...")
        print("-" * 70)
        
        xmp_start = time.time()
        xmp_stats = generate_all_xmp_sidecars(results, debug)
        xmp_time = time.time() - xmp_start
        
        print(f"XMP generation completed in {xmp_time*1000:.0f}ms")
        print(f"Written: {xmp_stats['written']} files")
        if xmp_stats['failed'] > 0:
            print(f"Failed: {xmp_stats['failed']} files")
        
        # Show rating distribution
        print(f"\nStar Rating Distribution:")
        for stars in range(5, -1, -1):
            count = xmp_stats['rating_counts'].get(stars, 0)
            bar = "★" * stars + "☆" * (5 - stars)
            print(f"  {bar} ({stars}): {count} photos")
    
    total_time = time.time() - total_start
    
    # Summary
    print(f"\n{'='*70}")
    print(f"SUMMARY")
    print(f"{'='*70}")
    print(f"Total images:    {len(image_files)}")
    if stats['raw_count'] > 0:
        print(f"  - Regular:     {stats['regular_count']}")
        print(f"  - RAW:         {stats['raw_count']}")
    print(f"")
    print(f"BLUR ANALYSIS (Local):")
    print(f"  Sharp:         {stats['sharp_count']} ✓")
    print(f"  Blurry:        {stats['blurry_count']} ✗")
    if stats['error_count'] > 0:
        print(f"  Errors:        {stats['error_count']}")
    print(f"")
    print(f"FACE/BLINK ANALYSIS (AWS Rekognition):")
    print(f"  Eyes Open:     {stats['open_count']} ✓")
    print(f"  Blinks:        {stats['blink_count']} ✗")
    print(f"  No Face:       {stats['no_face_count']}")
    print(f"")
    print(f"DUPLICATE GROUPING (Local - EXIF):")
    print(f"  Burst Groups:  {stats['duplicate_groups']}")
    print(f"  Duplicates:    {stats['duplicates_found']} ✗")
    print(f"  Unique:        {stats['unique_count']} ✓")
    if stats['no_exif_count'] > 0:
        print(f"  No EXIF:       {stats['no_exif_count']} (can't group)")
    
    # XMP Stats
    if xmp_stats:
        print(f"")
        print(f"XMP SIDECAR FILES (Lightroom):")
        print(f"  Generated:     {xmp_stats['written']} ✓")
        if xmp_stats['failed'] > 0:
            print(f"  Failed:        {xmp_stats['failed']} ✗")
        print(f"  5★ (Perfect):  {xmp_stats['rating_counts'].get(5, 0)}")
        print(f"  4★ (Good):     {xmp_stats['rating_counts'].get(4, 0)}")
        print(f"  3★ (OK):       {xmp_stats['rating_counts'].get(3, 0)}")
        print(f"  2★ (Issues):   {xmp_stats['rating_counts'].get(2, 0)}")
        print(f"  1★ (Reject):   {xmp_stats['rating_counts'].get(1, 0)}")
    
    print(f"{'='*70}")
    print(f"Total time:      {total_time:.1f} seconds ({total_time/60:.1f} minutes)")
    print(f"Avg per image:   {(total_time/len(image_files))*1000:.0f}ms")
    print(f"AWS Cost:        ~${len(image_files) * 0.001:.2f}")
    print(f"{'='*70}\n")
    
    # Generate Excel report
    print("Generating Excel report...")
    generate_excel_report(results, folder_path, total_time, stats)
    
    return results


# ============================================================
# EXCEL REPORT
# ============================================================

def generate_excel_report(results, folder_path, total_time, stats):
    """
    Generate a professional Excel report with the analysis results.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Photo Analysis"
    
    # Styles
    header_font = Font(bold=True, color="FFFFFF", size=11)
    header_fill = PatternFill(start_color="FF9900", end_color="FF9900", fill_type="solid")  # AWS Orange
    sharp_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    blurry_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
    blink_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
    open_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    no_face_fill = PatternFill(start_color="EDEDED", end_color="EDEDED", fill_type="solid")
    error_fill = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
    keep_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")  # Green
    duplicate_fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")  # Red
    unique_fill = PatternFill(start_color="EDEDED", end_color="EDEDED", fill_type="solid")  # Gray
    border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )
    
    # Title
    ws.merge_cells('A1:N1')
    ws['A1'] = "AI Photo Culling Report (AWS Rekognition)"
    ws['A1'].font = Font(bold=True, size=18, color="FF9900")
    ws['A1'].alignment = Alignment(horizontal='center')
    
    # Summary info
    ws['A3'] = "Folder:"
    ws['B3'] = folder_path
    ws['A4'] = "Date:"
    ws['B4'] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ws['A5'] = "Total Time:"
    ws['B5'] = f"{total_time:.1f} seconds ({total_time/60:.1f} min)"
    ws['A6'] = "Total Images:"
    ws['B6'] = len(results)
    ws['A7'] = "AWS Cost:"
    ws['B7'] = f"~${len(results) * 0.001:.2f}"
    
    for row in range(3, 8):
        ws[f'A{row}'].font = Font(bold=True)
    
    # Stats boxes
    ws['A9'] = "BLUR ANALYSIS"
    ws['A9'].font = Font(bold=True, size=12)
    ws['A10'] = "Sharp:"
    ws['B10'] = stats['sharp_count']
    ws['B10'].fill = sharp_fill
    ws['A11'] = "Blurry:"
    ws['B11'] = stats['blurry_count']
    ws['B11'].fill = blurry_fill
    
    ws['D9'] = "FACE/BLINK (AWS)"
    ws['D9'].font = Font(bold=True, size=12)
    ws['D10'] = "Eyes Open:"
    ws['E10'] = stats['open_count']
    ws['E10'].fill = open_fill
    ws['D11'] = "Blinks:"
    ws['E11'] = stats['blink_count']
    ws['E11'].fill = blink_fill
    ws['D12'] = "No Face:"
    ws['E12'] = stats['no_face_count']
    ws['E12'].fill = no_face_fill
    
    ws['G9'] = "DUPLICATES"
    ws['G9'].font = Font(bold=True, size=12)
    ws['G10'] = "Burst Groups:"
    ws['H10'] = stats.get('duplicate_groups', 0)
    ws['G11'] = "Duplicates:"
    ws['H11'] = stats.get('duplicates_found', 0)
    ws['H11'].fill = duplicate_fill
    ws['G12'] = "Unique:"
    ws['H12'] = stats.get('unique_count', 0)
    ws['H12'].fill = unique_fill
    
    for row in range(10, 13):
        ws[f'A{row}'].font = Font(bold=True)
        ws[f'D{row}'].font = Font(bold=True)
        ws[f'G{row}'].font = Font(bold=True)
    
    # Data table headers
    headers = ["#", "Filename", "Type", "Stars", "Blur Score", "Blur Status", "Faces", "Blinks", "Eye Status", "AWS Sharp", "AWS Bright", "Timestamp", "Group", "Dup Status"]
    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=14, column=col, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')
        cell.border = border
    
    # Data rows - sort by group_id then timestamp for better readability
    sorted_results = sorted(results, key=lambda x: (
        x.get('group_id') or 9999,  # Ungrouped at end
        x.get('timestamp') or datetime.min
    ))
    
    # Star rating fills
    star_fills = {
        5: PatternFill(start_color="00B050", end_color="00B050", fill_type="solid"),  # Dark green
        4: PatternFill(start_color="92D050", end_color="92D050", fill_type="solid"),  # Light green
        3: PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid"),  # Yellow
        2: PatternFill(start_color="FFC000", end_color="FFC000", fill_type="solid"),  # Orange
        1: PatternFill(start_color="FF0000", end_color="FF0000", fill_type="solid"),  # Red
        0: PatternFill(start_color="808080", end_color="808080", fill_type="solid"),  # Gray
    }
    
    for i, result in enumerate(sorted_results, 1):
        row = 14 + i
        
        ws.cell(row=row, column=1, value=i).border = border
        ws.cell(row=row, column=2, value=result['filename']).border = border
        
        # Type column (RAW or IMG)
        file_type = "RAW" if result.get('is_raw') else "IMG"
        type_cell = ws.cell(row=row, column=3, value=file_type)
        type_cell.border = border
        type_cell.alignment = Alignment(horizontal='center')
        if file_type == "RAW":
            type_cell.fill = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")  # Light green
        
        # Star rating column
        star_rating = result.get('star_rating', 0)
        star_display = "★" * star_rating + "☆" * (5 - star_rating)
        star_cell = ws.cell(row=row, column=4, value=star_display)
        star_cell.border = border
        star_cell.alignment = Alignment(horizontal='center')
        star_cell.fill = star_fills.get(star_rating, star_fills[0])
        if star_rating >= 4:
            star_cell.font = Font(color="FFFFFF", bold=True)
        elif star_rating <= 1:
            star_cell.font = Font(color="FFFFFF", bold=True)
        
        ws.cell(row=row, column=5, value=round(result['blur_score'], 2)).border = border
        
        blur_cell = ws.cell(row=row, column=6, value=result['blur_status'])
        blur_cell.border = border
        blur_cell.alignment = Alignment(horizontal='center')
        if result['blur_status'] == "SHARP":
            blur_cell.fill = sharp_fill
        elif result['blur_status'] == "BLURRY":
            blur_cell.fill = blurry_fill
        else:
            blur_cell.fill = error_fill
        
        ws.cell(row=row, column=7, value=result['num_faces']).border = border
        ws.cell(row=row, column=8, value=result['num_blinks']).border = border
        
        eye_cell = ws.cell(row=row, column=9, value=result['eye_status'])
        eye_cell.border = border
        eye_cell.alignment = Alignment(horizontal='center')
        if result['eye_status'] == "OPEN":
            eye_cell.fill = open_fill
        elif result['eye_status'] == "BLINK":
            eye_cell.fill = blink_fill
        else:
            eye_cell.fill = no_face_fill
        
        ws.cell(row=row, column=10, value=round(result.get('aws_sharpness', 0), 1)).border = border
        ws.cell(row=row, column=11, value=round(result.get('aws_brightness', 0), 1)).border = border
        
        # Timestamp column
        timestamp_str = result['timestamp'].strftime("%Y-%m-%d %H:%M:%S") if result.get('timestamp') else "No EXIF"
        ws.cell(row=row, column=12, value=timestamp_str).border = border
        
        # Group ID column
        group_cell = ws.cell(row=row, column=13, value=result.get('group_id') or "-")
        group_cell.border = border
        group_cell.alignment = Alignment(horizontal='center')
        
        # Duplicate Status column
        dup_status = result.get('duplicate_status', 'UNKNOWN')
        dup_cell = ws.cell(row=row, column=14, value=dup_status)
        dup_cell.border = border
        dup_cell.alignment = Alignment(horizontal='center')
        if dup_status == "KEEP":
            dup_cell.fill = keep_fill
        elif dup_status == "DUPLICATE":
            dup_cell.fill = duplicate_fill
        else:
            dup_cell.fill = unique_fill
    
    # Column widths
    ws.column_dimensions['A'].width = 5
    ws.column_dimensions['B'].width = 30
    ws.column_dimensions['C'].width = 6
    ws.column_dimensions['D'].width = 10
    ws.column_dimensions['E'].width = 11
    ws.column_dimensions['F'].width = 11
    ws.column_dimensions['G'].width = 7
    ws.column_dimensions['H'].width = 7
    ws.column_dimensions['I'].width = 11
    ws.column_dimensions['J'].width = 10
    ws.column_dimensions['K'].width = 10
    ws.column_dimensions['L'].width = 20
    ws.column_dimensions['M'].width = 7
    ws.column_dimensions['N'].width = 12
    
    # Save
    folder_name = Path(folder_path).name
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    excel_filename = f"cull_report_aws_{folder_name}_{timestamp}.xlsx"
    wb.save(excel_filename)
    
    print(f"✅ Report saved: {excel_filename}")


# ============================================================
# XMP SIDECAR FILES (Lightroom Integration)
# ============================================================

def calculate_star_rating(result: dict) -> int:
    """
    Calculate star rating (0-5) based on analysis results.
    
    Rating Logic:
        5 stars: Sharp + Eyes Open + KEEP/UNIQUE (best of burst or standalone)
        4 stars: Sharp + Eyes Open + DUPLICATE (good but not best in burst)
        3 stars: Sharp + No Face (landscape/object photo, sharp)
        2 stars: Sharp + Blink (sharp but someone blinked)
        1 star:  Blurry (regardless of other factors)
        0 stars: Error or RAW processing failed
    
    Returns:
        int: Star rating from 0 to 5
    """
    blur_status = result.get('blur_status', 'ERROR')
    eye_status = result.get('eye_status', 'ERROR')
    dup_status = result.get('duplicate_status', 'UNIQUE')
    
    # Error cases
    if blur_status in ('ERROR', 'RAW_ERROR'):
        return 0
    
    # Blurry = 1 star (reject)
    if blur_status == 'BLURRY':
        return 1
    
    # Sharp photos - rate based on face/eye status and duplicate status
    if blur_status == 'SHARP':
        if eye_status == 'OPEN':
            # Sharp + Eyes Open
            if dup_status in ('KEEP', 'UNIQUE', 'NO_EXIF'):
                return 5  # Best photo - keep
            else:  # DUPLICATE
                return 4  # Good but not best in burst
        elif eye_status == 'NO FACE':
            # Sharp + No Face (landscape, object, etc.)
            if dup_status in ('KEEP', 'UNIQUE', 'NO_EXIF'):
                return 3  # Decent - no face to evaluate
            else:
                return 2  # Duplicate landscape
        elif eye_status == 'BLINK':
            # Sharp but blink detected
            return 2  # Reject - blink
        else:
            return 2  # Unknown eye status
    
    return 0  # Fallback


def generate_xmp_content(result: dict, star_rating: int) -> str:
    """
    Generate XMP sidecar file content for Lightroom.
    
    XMP format follows Adobe's XMP specification for Lightroom compatibility.
    """
    # Get metadata
    filename = result.get('filename', 'unknown')
    blur_score = result.get('blur_score', 0)
    blur_status = result.get('blur_status', 'UNKNOWN')
    eye_status = result.get('eye_status', 'UNKNOWN')
    num_faces = result.get('num_faces', 0)
    num_blinks = result.get('num_blinks', 0)
    dup_status = result.get('duplicate_status', 'UNKNOWN')
    group_id = result.get('group_id', None)
    aws_sharpness = result.get('aws_sharpness', 0)
    
    # Build label based on status
    if blur_status == 'BLURRY':
        color_label = 'Red'
    elif eye_status == 'BLINK':
        color_label = 'Yellow'
    elif dup_status == 'DUPLICATE':
        color_label = 'Blue'
    elif star_rating >= 4:
        color_label = 'Green'
    else:
        color_label = ''
    
    # Build description with analysis details
    description_parts = [
        f"AI Culling Analysis:",
        f"Blur: {blur_status} (score: {blur_score:.1f})",
        f"Eyes: {eye_status} (faces: {num_faces}, blinks: {num_blinks})",
        f"Duplicate: {dup_status}" + (f" (group {group_id})" if group_id else ""),
        f"AWS Sharpness: {aws_sharpness:.1f}",
        f"Rating: {star_rating} stars"
    ]
    description = " | ".join(description_parts)
    
    # XMP template (Adobe Lightroom compatible)
    xmp_content = f'''<?xml version="1.0" encoding="UTF-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="AI Photo Culling">
    <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
        <rdf:Description rdf:about=""
            xmlns:xmp="http://ns.adobe.com/xap/1.0/"
            xmlns:dc="http://purl.org/dc/elements/1.1/"
            xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"
            xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"
            xmlns:lr="http://ns.adobe.com/lightroom/1.0/"
            xmp:Rating="{star_rating}"
            xmp:Label="{color_label}"
            photoshop:Urgency="{5 - star_rating}">
            <dc:description>
                <rdf:Alt>
                    <rdf:li xml:lang="x-default">{description}</rdf:li>
                </rdf:Alt>
            </dc:description>
            <dc:subject>
                <rdf:Bag>
                    <rdf:li>AI-Culled</rdf:li>
                    <rdf:li>{blur_status}</rdf:li>
                    <rdf:li>{eye_status.replace(" ", "-")}</rdf:li>
                    <rdf:li>{dup_status}</rdf:li>
                    <rdf:li>Rating-{star_rating}</rdf:li>
                </rdf:Bag>
            </dc:subject>
        </rdf:Description>
    </rdf:RDF>
</x:xmpmeta>'''
    
    return xmp_content


def write_xmp_sidecar(result: dict, debug: bool = False) -> bool:
    """
    Write XMP sidecar file for an image.
    
    Creates a .xmp file next to the original image with the same base name.
    Example: IMG_001.jpg -> IMG_001.xmp
             DSC_0001.ARW -> DSC_0001.xmp
    
    Returns:
        bool: True if XMP was written successfully
    """
    try:
        filepath = result.get('filepath', '')
        if not filepath:
            return False
        
        # Calculate star rating
        star_rating = calculate_star_rating(result)
        result['star_rating'] = star_rating  # Store for reporting
        
        # Generate XMP content
        xmp_content = generate_xmp_content(result, star_rating)
        
        # Create XMP filename (same name, .xmp extension)
        image_path = Path(filepath)
        xmp_path = image_path.with_suffix('.xmp')
        
        # Write XMP file
        with open(xmp_path, 'w', encoding='utf-8') as f:
            f.write(xmp_content)
        
        if debug:
            print(f"    [DEBUG] XMP written: {xmp_path.name} (Rating: {star_rating}★)")
        
        return True
        
    except Exception as e:
        if debug:
            print(f"    [DEBUG] XMP write error: {str(e)}")
        return False


def generate_all_xmp_sidecars(results: list, debug: bool = False) -> dict:
    """
    Generate XMP sidecar files for all analyzed images.
    
    Returns:
        dict: Statistics about XMP generation
    """
    stats = {
        'total': len(results),
        'written': 0,
        'failed': 0,
        'rating_counts': {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    }
    
    for result in results:
        success = write_xmp_sidecar(result, debug)
        
        if success:
            stats['written'] += 1
            rating = result.get('star_rating', 0)
            stats['rating_counts'][rating] = stats['rating_counts'].get(rating, 0) + 1
        else:
            stats['failed'] += 1
    
    return stats


# ============================================================
# AUTO-ORGANIZE (Move photos to folders by rating)
# ============================================================

def organize_photos_by_rating(results: list, base_folder: str, copy_mode: bool = False, debug: bool = False) -> dict:
    """
    Organize photos into subfolders based on their star rating.
    
    Folder structure:
        _KEEP/      - 5★ perfect photos (sharp + eyes open + best)
        _REVIEW/    - 2-4★ photos that need manual review
        _REJECT/    - 1★ and 0★ photos (blurry, errors)
    
    Args:
        results: List of analysis results with 'filepath' and 'star_rating'
        base_folder: The original folder containing the photos
        copy_mode: If True, copy files. If False, move files.
        debug: Print debug messages
        
    Returns:
        dict: Statistics about organization
    """
    import shutil
    
    base_path = Path(base_folder)
    
    # Create subfolders
    keep_folder = base_path / "_KEEP"
    review_folder = base_path / "_REVIEW"
    reject_folder = base_path / "_REJECT"
    
    keep_folder.mkdir(exist_ok=True)
    review_folder.mkdir(exist_ok=True)
    reject_folder.mkdir(exist_ok=True)
    
    stats = {
        'keep': 0,
        'review': 0,
        'reject': 0,
        'failed': 0,
        'mode': 'copy' if copy_mode else 'move'
    }
    
    operation = shutil.copy2 if copy_mode else shutil.move
    
    for result in results:
        try:
            filepath = result.get('filepath', '')
            if not filepath or not os.path.exists(filepath):
                stats['failed'] += 1
                continue
            
            star_rating = result.get('star_rating', 0)
            src_path = Path(filepath)
            xmp_path = src_path.with_suffix('.xmp')
            
            # Determine destination folder
            if star_rating >= 5:
                dest_folder = keep_folder
                stats['keep'] += 1
            elif star_rating >= 2:
                dest_folder = review_folder
                stats['review'] += 1
            else:
                dest_folder = reject_folder
                stats['reject'] += 1
            
            # Move/copy image file
            dest_path = dest_folder / src_path.name
            if src_path.exists() and not dest_path.exists():
                operation(str(src_path), str(dest_path))
                if debug:
                    print(f"    [DEBUG] {'Copied' if copy_mode else 'Moved'}: {src_path.name} -> {dest_folder.name}/")
            
            # Move/copy XMP file if exists
            if xmp_path.exists():
                xmp_dest = dest_folder / xmp_path.name
                if not xmp_dest.exists():
                    operation(str(xmp_path), str(xmp_dest))
                    
        except Exception as e:
            if debug:
                print(f"    [DEBUG] Organize error for {filepath}: {str(e)}")
            stats['failed'] += 1
    
    return stats


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":
    # Parse arguments
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    debug = "debug" in [arg.lower() for arg in sys.argv[2:]]
    
    # Check for custom threshold
    for arg in sys.argv[2:]:
        try:
            CONFIG['blur_threshold'] = float(arg)
        except ValueError:
            pass
    
    analyze_folder(folder, debug)
