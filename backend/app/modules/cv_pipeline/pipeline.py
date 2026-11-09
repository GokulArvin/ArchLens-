"""
Module B: Computer Vision Pipeline
Converts architecture diagrams → structured architectural intent (G_I)

Stages:
1. Preprocessing (resize, normalize, denoise)
2. Edge detection (Canny/LoG/DoG baselines)
3. Component detection (YOLO)
4. Segmentation (U-Net)
5. ViT semantic understanding
6. CLIP zero-shot classification
7. Few-shot adaptation
8. Relationship extraction
"""

try:
    import cv2
except ImportError:
    cv2 = None
import numpy as np
from pathlib import Path
from typing import List, Dict, Any, Optional
from abc import ABC, abstractmethod
import logging

from app.modules.cv_pipeline.segmentation import RegionProposalSegmenter
from app.modules.interface_contracts import extract_ocr_operations

logger = logging.getLogger(__name__)

# Sprint 1 / D2 resolution policy (see docs/cv_pipeline_note.md). Centralized
# here so it's enforced, not just described.
ALLOWED_INPUT_EXTENSIONS = {".png", ".jpg", ".jpeg"}
DEFAULT_MAX_SIZE = 1920  # longest side, in pixels; aspect ratio preserved
DEFAULT_CLAHE_CLIP_LIMIT = 2.0
DEFAULT_CLAHE_TILE_GRID_SIZE = (8, 8)
DEFAULT_CLIP_TYPE_MIN_CONFIDENCE = 0.8
COMPONENT_TYPE_LABEL_ALIASES = {
    "database": ("database", "db", "postgres", "postgresql", "mysql", "mongodb"),
    "service": ("service", "microservice", "backend"),
    "queue": ("queue", "message queue", "event bus", "kafka", "rabbitmq"),
    "gateway": ("gateway", "api gateway", "ingress"),
    "frontend": ("frontend", "front end", "user interface", "ui"),
    "cache": ("cache", "redis", "memcached"),
    "external": ("external", "third party", "third-party"),
}


def component_type_from_label(label: str) -> Optional[str]:
    normalized_label = label.strip().lower().replace("_", " ")
    return next(
        (component_type for component_type, aliases in COMPONENT_TYPE_LABEL_ALIASES.items() if normalized_label in aliases),
        None,
    )


def select_component_type(
    clip_scores: Dict[str, float],
    label: Optional[str] = None,
    min_confidence: float = DEFAULT_CLIP_TYPE_MIN_CONFIDENCE,
) -> str:
    """Pick the winning CLIP type, or "unknown" if CLIP produced no real signal.

    Audit-pass fix: CLIPClassifier.classify() returns all-zero scores when
    no CLIP model is loaded. A bare max(scores, key=scores.get) tie-breaks
    to the first entry in COMPONENT_TYPE_MAP ("database"), which silently
    mistyped every single component as a database whenever CLIP wasn't
    available - this guards that case explicitly instead.
    """
    if label and (label_type := component_type_from_label(label)):
        return label_type

    if not clip_scores or not any(clip_scores.values()):
        return "unknown"

    winner = max(clip_scores, key=clip_scores.get)
    if float(clip_scores[winner]) < min_confidence:
        return "unknown"
    return winner


class BaseComponentDetector(ABC):
    """Abstract base class for all component-detection backends.

    Subclasses must implement detect(). Returns [] on any failure — never raises.
    DetectionResult dict shape: {bbox: [x1,y1,x2,y2], confidence: float, class_id: int, class_name: str}
    """

    @abstractmethod
    def detect(self, img: np.ndarray) -> List[Dict[str, Any]]:
        """Detect architectural components in a BGR uint8 image.

        Returns a list of DetectionResult dicts, or [] on any failure.
        """


class CVPreprocessor:
    """Stage 1: Image preprocessing pipeline."""

    def __init__(
        self,
        max_size: int = DEFAULT_MAX_SIZE,
        clahe_clip_limit: float = DEFAULT_CLAHE_CLIP_LIMIT,
        clahe_tile_grid_size: tuple = DEFAULT_CLAHE_TILE_GRID_SIZE,
    ):
        self.max_size = max_size
        self.clahe_clip_limit = clahe_clip_limit
        self.clahe_tile_grid_size = clahe_tile_grid_size

    def load(self, image_path: str) -> np.ndarray:
        """Validate format policy and load an image as BGR (OpenCV default)."""
        suffix = Path(image_path).suffix.lower()
        if suffix not in ALLOWED_INPUT_EXTENSIONS:
            raise ValueError(
                f"Unsupported input format '{suffix}' for {image_path}; "
                f"allowed: {sorted(ALLOWED_INPUT_EXTENSIONS)}"
            )

        img = cv2.imread(image_path)
        if img is None:
            raise ValueError(f"Cannot load image: {image_path}")
        return img

    def to_rgb(self, img: np.ndarray) -> np.ndarray:
        return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)

    def to_grayscale(self, img: np.ndarray) -> np.ndarray:
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    def preprocess(self, image_path: str, color_mode: str = "bgr") -> np.ndarray:
        """Load and preprocess an architecture diagram image.

        color_mode: "bgr" (default, OpenCV's native order), "rgb", or
        "grayscale". Resize/normalize always run on the BGR representation;
        color_mode only affects the array returned at the end.
        """
        img = self.load(image_path)

        # Resize maintaining aspect ratio
        img = self._resize(img)
        # Normalize
        img = self._normalize(img)

        if color_mode == "bgr":
            pass
        elif color_mode == "rgb":
            img = self.to_rgb(img)
        elif color_mode == "grayscale":
            img = self.to_grayscale(img)
        else:
            raise ValueError(f"Unknown color_mode '{color_mode}'; expected bgr, rgb or grayscale")

        logger.info(f"Preprocessed image: {image_path} → shape {img.shape}, color_mode={color_mode}")
        return img

    def _resize(self, img: np.ndarray) -> np.ndarray:
        h, w = img.shape[:2]
        if max(h, w) > self.max_size:
            scale = self.max_size / max(h, w)
            img = cv2.resize(img, (int(w * scale), int(h * scale)))
        return img

    def _normalize(self, img: np.ndarray) -> np.ndarray:
        # CLAHE for contrast enhancement
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        clahe = cv2.createCLAHE(clipLimit=self.clahe_clip_limit, tileGridSize=self.clahe_tile_grid_size)
        lab[:, :, 0] = clahe.apply(lab[:, :, 0])
        return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    def denoise(
        self,
        img: np.ndarray,
        h: float = 10,
        h_color: float = 10,
        template_window_size: int = 7,
        search_window_size: int = 21,
    ) -> np.ndarray:
        return cv2.fastNlMeansDenoisingColored(img, None, h, h_color, template_window_size, search_window_size)


class EdgeDetector:
    """Stage 2: Edge detection baselines (Canny, LoG, DoG)."""

    def canny(self, img: np.ndarray, low: int = 50, high: int = 150) -> np.ndarray:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return cv2.Canny(gray, low, high)

    def log(self, img: np.ndarray, sigma: float = 1.0) -> np.ndarray:
        """Laplacian of Gaussian edge detection."""
        from scipy.ndimage import gaussian_laplace
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
        result = gaussian_laplace(gray, sigma=sigma)
        max_val = np.abs(result).max()
        if max_val == 0:
            return np.zeros_like(gray, dtype=np.uint8)
        return np.uint8(np.abs(result) / max_val * 255)

    def dog(
        self, img: np.ndarray, sigma1: float = 1.0, sigma2: float = 2.0
    ) -> np.ndarray:
        """Difference of Gaussians edge detection."""
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
        g1 = cv2.GaussianBlur(gray, (0, 0), sigma1)
        g2 = cv2.GaussianBlur(gray, (0, 0), sigma2)
        dog_result = np.abs(g1 - g2)
        max_val = dog_result.max()
        if max_val == 0:
            return np.zeros_like(gray, dtype=np.uint8)
        return np.uint8(dog_result / max_val * 255)


class ComponentDetector(BaseComponentDetector):
    """Stage 3: YOLO-based component detection."""

    def __init__(self, model_path: Optional[str] = None, confidence: float = 0.5):
        self.confidence = confidence
        self.model = None
        if model_path:
            self._load_model(model_path)

    def _load_model(self, model_path: str):
        try:
            from ultralytics import YOLO
            self.model = YOLO(model_path)
            logger.info(f"YOLO model loaded from {model_path}")
        except Exception as e:
            logger.warning(f"Could not load YOLO model: {e}. Using placeholder.")

    def detect(self, img: np.ndarray) -> List[Dict[str, Any]]:
        """Detect architectural components in the image."""
        if self.model is None:
            logger.warning("No YOLO model loaded — returning empty detections.")
            return []

        results = self.model(img, conf=self.confidence)
        detections = []
        for r in results:
            for box in r.boxes:
                detections.append({
                    "bbox": box.xyxy[0].tolist(),
                    "confidence": float(box.conf[0]),
                    "class_id": int(box.cls[0]),
                    "class_name": r.names[int(box.cls[0])],
                })
        return detections


class FasterRCNNDetector(BaseComponentDetector):
    """Faster R-CNN component detector using torchvision pretrained COCO weights.

    Lazy initialisation: model loaded on first detect() call.
    Graceful degradation: returns [] if torch/torchvision unavailable or weights fail.
    """

    # Standard 91-class COCO label map (torchvision order)
    COCO_CLASSES: List[str] = [
        "__background__", "person", "bicycle", "car", "motorcycle", "airplane",
        "bus", "train", "truck", "boat", "traffic light", "fire hydrant",
        "N/A", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
        "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "N/A",
        "backpack", "umbrella", "N/A", "N/A", "handbag", "tie", "suitcase",
        "frisbee", "skis", "snowboard", "sports ball", "kite", "baseball bat",
        "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
        "N/A", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana",
        "apple", "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza",
        "donut", "cake", "chair", "couch", "potted plant", "bed", "N/A",
        "dining table", "N/A", "N/A", "toilet", "N/A", "tv", "laptop", "mouse",
        "remote", "keyboard", "cell phone", "microwave", "oven", "toaster",
        "sink", "refrigerator", "N/A", "book", "clock", "vase", "scissors",
        "teddy bear", "hair drier", "toothbrush",
    ]

    def __init__(self, confidence: float = 0.5) -> None:
        self.confidence = confidence
        self._model = None
        self._init_attempted = False

    def _get_model(self):
        """Lazy-initialise Faster R-CNN. Returns None on any failure."""
        if self._model is None and not self._init_attempted:
            self._init_attempted = True
            try:
                import torchvision
                weights = torchvision.models.detection.FasterRCNN_ResNet50_FPN_Weights.DEFAULT
                model = torchvision.models.detection.fasterrcnn_resnet50_fpn(weights=weights)
                model.eval()
                self._model = model
                logger.info("FasterRCNNDetector: model loaded (COCO pretrained)")
            except Exception as e:
                logger.warning(f"FasterRCNNDetector: model unavailable — {e}")
        return self._model

    def detect(self, img: np.ndarray) -> List[Dict[str, Any]]:
        """Run Faster R-CNN inference on a BGR uint8 image."""
        model = self._get_model()
        if model is None:
            return []
        try:
            import torch
            rgb = img[:, :, ::-1].copy()              # BGR → RGB
            tensor = rgb.astype(np.float32) / 255.0   # normalise to [0, 1]
            chw = np.transpose(tensor, (2, 0, 1))      # HWC → CHW
            t = torch.from_numpy(chw)

            with torch.no_grad():
                preds = model([t])[0]

            boxes  = preds["boxes"].cpu().numpy()
            labels = preds["labels"].cpu().numpy()
            scores = preds["scores"].cpu().numpy()

            results = []
            for box, label, score in zip(boxes, labels, scores):
                if float(score) >= self.confidence:
                    class_id = int(label)
                    class_name = (
                        self.COCO_CLASSES[class_id]
                        if class_id < len(self.COCO_CLASSES)
                        else str(class_id)
                    )
                    results.append({
                        "bbox":       [float(v) for v in box],
                        "confidence": float(score),
                        "class_id":   class_id,
                        "class_name": class_name,
                    })
            return results

        except Exception as e:
            logger.warning(f"FasterRCNNDetector.detect failed: {e}")
            return []


class CLIPClassifier:
    """Stage 6: CLIP zero-shot component classification."""

    COMPONENT_PROMPTS = [
        "a database component",
        "a web service or microservice",
        "a message queue or event bus",
        "an API gateway",
        "a frontend or user interface",
        "a cache or memory store",
        "an external system or third-party",
    ]

    COMPONENT_TYPE_MAP = {
        0: "database",
        1: "service",
        2: "queue",
        3: "gateway",
        4: "frontend",
        5: "cache",
        6: "external",
    }

    def __init__(self):
        self.model = None
        self.preprocess_fn = None
        self.load_error = None
        self._load_clip()

    def _load_clip(self):
        try:
            import clip
            import torch

            from app.modules.cv_pipeline.embeddings import DEFAULT_DOWNLOAD_ROOT

            device = "cuda" if torch.cuda.is_available() else "cpu"
            # Shares the cache dir with ComponentEmbedder (embeddings.py) so
            # the ~338MB ViT-B/32 weights are only ever downloaded once.
            self.model, self.preprocess_fn = clip.load("ViT-B/32", device=device, download_root=str(DEFAULT_DOWNLOAD_ROOT))
            self.model.eval()
            self.device = device
            logger.info("CLIP model loaded successfully")
        except Exception as e:
            self.load_error = str(e)
            logger.warning(f"CLIP not available: {e}")

    def classify(self, region: np.ndarray) -> Dict[str, float]:
        """Classify a component region using CLIP zero-shot."""
        if self.model is None:
            return {t: 0.0 for t in self.COMPONENT_TYPE_MAP.values()}

        import clip
        import torch
        from PIL import Image

        if region is None or region.size == 0:
            return {t: 0.0 for t in self.COMPONENT_TYPE_MAP.values()}
        pil_img = Image.fromarray(cv2.cvtColor(region, cv2.COLOR_BGR2RGB))
        image_input = self.preprocess_fn(pil_img).unsqueeze(0).to(self.device)
        text_tokens = clip.tokenize(self.COMPONENT_PROMPTS).to(self.device)

        with torch.inference_mode():
            logits_per_image, _ = self.model(image_input, text_tokens)
            probs = logits_per_image.softmax(dim=-1).cpu().numpy()[0]

        return {
            self.COMPONENT_TYPE_MAP[i]: float(probs[i])
            for i in range(len(self.COMPONENT_PROMPTS))
        }


class CVPipeline:
    """
    Main CV pipeline orchestrator.
    Converts architecture diagram → G_I (intended architecture graph).
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.preprocessor = CVPreprocessor()
        self.edge_detector = EdgeDetector()
        self.component_detector = ComponentDetector(
            model_path=self.config.get("yolo_model_path"),
            confidence=self.config.get("confidence", 0.5),
        )
        self.region_segmenter = RegionProposalSegmenter()
        self.use_region_fallback = self.config.get("use_region_fallback", True)
        self.clip_classifier = CLIPClassifier()
        self.ocr_enabled = self.config.get("use_ocr", True)
        self.ocr_model_storage_directory = self.config.get("ocr_model_storage_directory")
        self.ocr_reader = None
        self._ocr_init_attempted = False

    def analyze(self, image_path: str) -> Dict[str, Any]:
        """
        Full pipeline: image → components + relationships dict.
        Returns data matching the ArchGraph schema.
        """
        logger.info(f"Starting CV pipeline for: {image_path}")

        # Stage 1: Preprocess
        img = self.preprocessor.preprocess(image_path)

        # Stage 2: Edge detection (diagnostic signal; Stage 8 computes its
        # own Canny internally via geometry_relations.detect_lines, tuned
        # specifically for line/connector detection rather than this
        # stage's general-purpose edge map)
        edges = self.edge_detector.canny(img)
        edge_pixel_count = int((edges > 0).sum())

        # Stage 3: Component detection
        try:
            raw_detections = self.component_detector.detect(img)
        except Exception as exc:
            logger.warning("Component detector failed; trying region proposals: %s", exc)
            raw_detections = []
        detection_method = "yolo"
        if not raw_detections and self.use_region_fallback:
            raw_detections = self._region_proposal_detections(img)
            detection_method = (
                "filled_region"
                if any(det.get("class_name", "").startswith("filled_region_") for det in raw_detections)
                else "region_proposal"
            )

        # Stage 6: CLIP classification on each detected region
        components = []
        for i, det in enumerate(raw_detections):
            x1, y1, x2, y2 = [int(v) for v in det["bbox"]]
            region = img[y1:y2, x1:x2]
            clip_scores = self.clip_classifier.classify(region)
            ocr_result = self._read_component_label(region)
            ocr_confidence = float(ocr_result.confidence) if ocr_result else 0.0
            ocr_text = ocr_result.text.strip() if ocr_result else ""
            use_ocr_name = bool(ocr_text) and ocr_confidence >= self.config.get("ocr_min_confidence", 0.45)
            name = ocr_text if use_ocr_name else det.get("class_name", "unknown")
            type_label = ocr_text if use_ocr_name else det.get("class_name", "")
            comp_type = select_component_type(
                clip_scores,
                label=type_label,
                min_confidence=self.config.get("clip_type_min_confidence", DEFAULT_CLIP_TYPE_MIN_CONFIDENCE),
            )
            clip_max_confidence = max(clip_scores.values(), default=0.0)
            type_source = (
                "ocr_label" if component_type_from_label(type_label)
                else "clip" if comp_type != "unknown" and clip_max_confidence >= self.config.get("clip_type_min_confidence", DEFAULT_CLIP_TYPE_MIN_CONFIDENCE)
                else "unknown"
            )
            api_operations = extract_ocr_operations(
                getattr(self, "_last_ocr_results", []),
                min_confidence=self.config.get("ocr_operation_min_confidence", 0.55),
            )

            components.append({
                "id": str(i),
                "name": name,
                "type": comp_type,
                "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                "confidence": det["confidence"],
                "clip_scores": clip_scores,
                "metadata": {
                    "detection_method": detection_method,
                    "name_source": "ocr" if use_ocr_name else "detector",
                    "type_source": type_source,
                    **({
                        "api_operations": api_operations,
                        "api_operations_complete": False,
                    } if api_operations else {}),
                    **({
                        "ocr": {
                            "text": ocr_text,
                            "confidence": ocr_confidence,
                            "bbox": ocr_result.bbox,
                        }
                    } if ocr_result else {}),
                    **({"contour_points": det["contour_points"]} if det.get("contour_points") else {}),
                },
            })

        # Stage 8: Geometry-based relationship extraction (Sprint 5)
        relationships = self._extract_relationships(components, img)

        result = {
            "graph_type": "intended",
            "source": image_path,
            "components": components,
            "relationships": relationships,
            "edge_pixel_count": edge_pixel_count,
            "metadata": {
                "component_detection_method": detection_method,
                "component_count": len(components),
                "relationship_count": len(relationships),
            },
        }
        logger.info(
            f"CV pipeline complete: {len(components)} components, "
            f"{len(relationships)} relationships"
        )
        return result

    def _read_component_label(self, region: np.ndarray):
        """Return the strongest OCR result for a detected component crop.

        OCR is optional at runtime so diagrams can still be reviewed when
        EasyOCR or its local weights are unavailable. The bootstrap script
        installs and downloads those planned dependencies and models.
        """
        self._last_ocr_results = []
        if not getattr(self, "ocr_enabled", False):
            return None
        if not self._ocr_init_attempted:
            self._ocr_init_attempted = True
            try:
                from app.modules.cv_pipeline.ocr import RegionOCR

                if self.ocr_model_storage_directory:
                    self.ocr_reader = RegionOCR(model_storage_directory=self.ocr_model_storage_directory)
                else:
                    self.ocr_reader = RegionOCR()
            except Exception as exc:
                logger.warning("OCR unavailable; keeping detector label: %s", exc)
                self.ocr_enabled = False
                return None
        if self.ocr_reader is None:
            return None
        try:
            results = self.ocr_reader.read_text(region)
            self._last_ocr_results = results
            return max(results, key=lambda result: result.confidence) if results else None
        except Exception as exc:
            logger.warning("OCR failed for a component crop: %s", exc)
            return None

    def _region_proposal_detections(self, img: np.ndarray) -> List[Dict[str, Any]]:
        """Turn the retained contour segmenter into a conservative detector fallback.

        Region proposals are candidates, not semantic classifications. Their
        low confidence and provenance stay attached so alignment can abstain
        or a reviewer can supply explicit mappings.
        """
        # Filled service boxes are a stronger geometric signal than contours
        # around their text and the page frame. Fall back to generic contours
        # only when the diagram has no substantial blue/cyan filled boxes.
        proposals = self.region_segmenter.propose_filled_regions(img)
        proposal_source = "filled_region"
        if not proposals:
            proposals = self.region_segmenter.propose_regions(img)
            proposal_source = "region_proposal"
        height, width = img.shape[:2]
        selected: List[Dict[str, Any]] = []

        for proposal in sorted(proposals, key=lambda item: item.area, reverse=True):
            x1, y1, x2, y2 = proposal.bbox
            box_area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
            if box_area <= 0 or width <= 0 or height <= 0:
                continue

            # Suppress nested/near-duplicate contours while retaining separate
            # adjacent components. The threshold is intentionally permissive.
            duplicate = False
            for existing in selected:
                a1, b1, a2, b2 = existing["bbox"]
                ix1, iy1 = max(x1, a1), max(y1, b1)
                ix2, iy2 = min(x2, a2), min(y2, b2)
                intersection = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
                union = box_area + existing["box_area"] - intersection
                if union and intersection / union >= 0.85:
                    duplicate = True
                    break
            if duplicate:
                continue

            selected.append({
                "bbox": [x1, y1, x2, y2],
                "confidence": 0.35,
                "class_id": -1,
                "class_name": f"{proposal_source}_{len(selected) + 1}",
                "contour_points": proposal.contour_points,
                "box_area": box_area,
            })

            if len(selected) >= int(self.config.get("max_region_proposals", 100)):
                break

        for detection in selected:
            detection.pop("box_area", None)
        return selected

    def _extract_relationships(
        self,
        components: List[Dict],
        img: np.ndarray,
    ) -> List[Dict[str, Any]]:
        """
        Stage 8: geometry-based relationship extraction (Sprint 5).

        Wires in the real Hough-line extractor from geometry_relations.py -
        the project's strongest CV baseline (F1=0.581 on the full dataset,
        see docs/sprint5_vit_geometry_report.md) - rather than a placeholder.
        """
        if not components:
            return []

        from app.modules.cv_pipeline.geometry_relations import detect_lines, propose_directed_relations
        from app.schemas.models import ArchComponent, BoundingBox

        arch_components = [
            ArchComponent(id=c["id"], name=c["name"], type=c["type"], bbox=BoundingBox(**c["bbox"]), confidence=c["confidence"])
            for c in components
        ]
        lines = detect_lines(img)
        candidates = propose_directed_relations(lines, arch_components, img)
        relationships = []
        for candidate in candidates:
            relationship = candidate.to_dict()
            relationship["metadata"] = {
                "direction_verified": candidate.directed,
                "direction_method": candidate.evidence.get("method"),
            }
            relationships.append(relationship)
        return relationships
