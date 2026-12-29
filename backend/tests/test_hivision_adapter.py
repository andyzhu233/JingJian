"""使用已验证人像及本地 ONNX 权重的真实 CPU 集成单元测试，不下载模型。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from backend.app import hivision_adapter as adapter

PERSON = Path(__file__).resolve().parents[2] / "data/m0/inputs/person.jpg"


@pytest.fixture(scope="module")
def default_outputs(tmp_path_factory):
    return adapter.run_id_photo(PERSON, tmp_path_factory.mktemp("one-inch"), {})


def test_one_inch_blue_and_return_contract(default_outputs):
    assert [item["kind"] for item in default_outputs] == ["standard", "transparent"]
    for item in default_outputs:
        assert set(item) == {"kind", "path", "mime_type", "width", "height"}
        assert isinstance(item["path"], Path)
        assert (item["width"], item["height"]) == (295, 413)
    standard = default_outputs[0]
    assert standard["mime_type"] == "image/jpeg"
    with Image.open(standard["path"]) as image:
        assert image.format == "JPEG"
        assert image.mode == "RGB"
        assert image.size == (295, 413)
        assert image.info["dpi"] == (300, 300)
        np.testing.assert_allclose(image.getpixel((0, 0)), (67, 142, 219), atol=3)


def test_two_inch_white(tmp_path):
    outputs = adapter.run_id_photo(PERSON, tmp_path, {
        "width": 413, "height": 579, "background": "white", "export_transparent": False,
    })
    assert len(outputs) == 1
    assert (outputs[0]["width"], outputs[0]["height"]) == (413, 579)
    with Image.open(outputs[0]["path"]) as image:
        assert image.size == (413, 579)
        assert image.info["dpi"] == (300, 300)
        np.testing.assert_allclose(image.getpixel((0, 0)), (255, 255, 255), atol=3)


def test_custom_dimensions_dpi_and_hex_background(tmp_path):
    outputs = adapter.run_id_photo(PERSON, tmp_path, {
        "width": 360, "height": 480, "dpi": 600, "background": "#20A060",
    })
    for output in outputs:
        with Image.open(output["path"]) as image:
            assert image.size == (360, 480)
            assert image.info["dpi"] == pytest.approx((600, 600), abs=0.02)
    with Image.open(outputs[0]["path"]) as image:
        np.testing.assert_allclose(image.getpixel((0, 0)), (32, 160, 96), atol=3)


@pytest.mark.parametrize("background, rgb", [("blue", (67, 142, 219)), ("red", (255, 0, 0))])
def test_named_backgrounds(tmp_path, background, rgb):
    outputs = adapter.run_id_photo(PERSON, tmp_path, {
        "background": background, "export_transparent": False,
    })
    with Image.open(outputs[0]["path"]) as image:
        np.testing.assert_allclose(image.getpixel((0, 0)), rgb, atol=3)


def test_transparent_png_has_real_alpha(default_outputs):
    output = default_outputs[1]
    assert output["mime_type"] == "image/png"
    with Image.open(output["path"]) as image:
        assert image.format == "PNG"
        assert image.mode == "RGBA"
        assert image.size == (295, 413)
        assert image.info["dpi"] == pytest.approx((300, 300), abs=0.02)
        alpha = np.asarray(image.getchannel("A"))
        assert alpha.min() == 0
        assert alpha.max() == 255
        assert np.any((alpha > 0) & (alpha < 255))


@pytest.mark.parametrize("dpi, expected_size", [(300, (1795, 1205)), (600, (3590, 2410))])
def test_six_inch_print_layout(tmp_path, dpi, expected_size):
    outputs = adapter.run_id_photo(PERSON, tmp_path, {
        "dpi": dpi, "generate_print_layout": True, "export_transparent": False,
    })
    assert [item["kind"] for item in outputs] == ["standard", "print_layout"]
    output = outputs[1]
    assert output["mime_type"] == "image/jpeg"
    assert (output["width"], output["height"]) == expected_size
    with Image.open(output["path"]) as image:
        assert image.size == expected_size
        assert image.info["dpi"] == (dpi, dpi)
        assert image.getpixel((0, 0)) == (255, 255, 255)
        assert np.count_nonzero(np.asarray(image).min(axis=2) < 200) > 295 * 413


@pytest.mark.parametrize("limit_kb", [20, 5])
def test_jpeg_byte_limit(tmp_path, default_outputs, limit_kb):
    assert default_outputs[0]["path"].stat().st_size > limit_kb * 1024
    outputs = adapter.run_id_photo(PERSON, tmp_path, {
        "max_file_kb": limit_kb, "export_transparent": False,
    })
    assert outputs[0]["path"].stat().st_size <= limit_kb * 1024
    with Image.open(outputs[0]["path"]) as image:
        assert image.size == (295, 413)
        assert image.info["dpi"] == (300, 300)


def test_impossibly_small_byte_limit(tmp_path):
    output_dir = tmp_path / "unsatisfiable"
    with pytest.raises(ValueError) as error:
        adapter.run_id_photo(PERSON, output_dir, {"max_file_kb": 1})
    assert str(error.value) == (
        "MAX_FILE_KB_UNSATISFIABLE: 无法在指定文件大小限制内导出该规格证件照"
    )
    assert not output_dir.exists()


def test_solid_image_reports_face_not_found(tmp_path):
    person = tmp_path / "no-face.png"
    Image.new("RGB", (512, 512), "white").save(person)
    with pytest.raises(ValueError, match="FACE_NOT_FOUND"):
        adapter.run_id_photo(person, tmp_path / "result", {})


def test_multiple_faces_reported(tmp_path):
    with Image.open(PERSON) as source:
        pair = Image.new("RGB", (source.width * 2, source.height))
        pair.paste(source, (0, 0))
        pair.paste(source, (source.width, 0))
    person = tmp_path / "two-faces.png"
    pair.save(person)
    with pytest.raises(ValueError, match="MULTIPLE_FACES"):
        adapter.run_id_photo(person, tmp_path / "result", {})


def test_glasses_portrait_does_not_detect_clothing_as_second_face(tmp_path):
    # Synthetic ImageGen portrait with glasses and a patterned jacket.
    person = Path(__file__).parent / "fixtures/glasses.jpg"
    outputs = adapter.run_id_photo(person, tmp_path, {
        "width": 295, "height": 413, "background": "blue",
    })
    with Image.open(outputs[0]["path"]) as image:
        assert image.size == (295, 413)
    with Image.open(outputs[1]["path"]) as image:
        assert image.getchannel("A").getextrema() == (0, 255)


def test_models_are_cached_and_cpu_only(tmp_path):
    adapter.run_id_photo(PERSON, tmp_path / "first", {"export_transparent": False})
    creator = adapter._CREATOR
    matting_session = adapter._MATTING_SESSION
    detector = adapter.face_detector.mtcnn
    adapter.run_id_photo(PERSON, tmp_path / "second", {"export_transparent": False})
    assert adapter._CREATOR is creator
    assert adapter._MATTING_SESSION is matting_session
    assert adapter.face_detector.mtcnn is detector
    assert matting_session.get_providers() == ["CPUExecutionProvider"]
    for name in ("pnet", "rnet", "onet"):
        session = getattr(detector, f"_MTCNN__{name}")[0]
        assert session.get_providers() == ["CPUExecutionProvider"]


def test_shared_creator_keeps_concurrent_outputs_separate(tmp_path):
    with ThreadPoolExecutor(max_workers=2) as pool:
        white = pool.submit(adapter.run_id_photo, PERSON, tmp_path / "white", {
            "background": "white", "export_transparent": False,
        })
        red = pool.submit(adapter.run_id_photo, PERSON, tmp_path / "red", {
            "background": "red", "export_transparent": False,
        })
        white_output, red_output = white.result()[0], red.result()[0]
    with Image.open(white_output["path"]) as image:
        np.testing.assert_allclose(image.getpixel((0, 0)), (255, 255, 255), atol=3)
    with Image.open(red_output["path"]) as image:
        np.testing.assert_allclose(image.getpixel((0, 0)), (255, 0, 0), atol=3)


def test_smooth_outline_reduces_jagged_steps_and_preserves_hair():
    alpha = np.zeros((413, 295), dtype=np.uint8)
    alpha[20:90, 115] = 200
    edge = np.where((np.arange(413) // 2) % 2, 80, 83)
    for y in range(120, 413):
        alpha[y, edge[y]:220] = 255
    refined = adapter._smooth_outline(alpha)
    # The integrated opacity of each row follows the subpixel edge position.
    before = alpha[240:400].sum(axis=1).std()
    after = refined[240:400].sum(axis=1).std()
    assert after < before * 0.5
    assert refined[50, 115] > 128
    assert refined[300, 10] == 0
    assert refined[300, 160] == 255
    assert abs(int(refined[240:400].sum()) - int(alpha[240:400].sum())) < 160 * 255


@pytest.mark.parametrize("size,dpi", [((295, 413), 72), ((413, 579), 96), ((1200, 1600), 300)])
def test_oversize_print_fits_once(size, dpi):
    photo = Image.new("RGB", size, "navy")
    sheet = adapter._print_sheet(photo, dpi)
    assert sheet.size == (round(1795 * dpi / 300), round(1205 * dpi / 300))
    assert sheet.getpixel((0, 0)) == (255, 255, 255)
    assert sheet.getpixel((sheet.width // 2, sheet.height // 2)) == (0, 0, 128)
    assert photo.size == size
