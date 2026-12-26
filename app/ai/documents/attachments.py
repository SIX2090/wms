"""AI-C07 本地附件预处理。失败沿用助手日志及原回退结果，不请求模型。"""
import base64
import io
import logging

_logger = logging.getLogger('app')


def _ai_normalize_image_attachments(raw_attachments):
    if not isinstance(raw_attachments, list):
        return [], ''
    if len(raw_attachments) > 3:
        return [], '一次最多上传 3 张图片。'
    images = []
    allowed_types = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}
    for item in raw_attachments:
        if not isinstance(item, dict):
            continue
        data_url = str(item.get('data_url') or '').strip()
        mime_type = str(item.get('mime_type') or '').strip().lower()
        name = str(item.get('name') or '图片').strip()[:80]
        if not data_url.startswith('data:image/') or ';base64,' not in data_url:
            return [], '图片格式不正确，请上传 PNG、JPG、WEBP 或 GIF 图片。'
        header, b64_data = data_url.split(',', 1)
        header_type = header[5:].split(';', 1)[0].lower()
        mime_type = mime_type or header_type
        if mime_type not in allowed_types or header_type not in allowed_types:
            return [], '只支持 PNG、JPG、WEBP 或 GIF 图片。'
        if len(b64_data) > 14 * 1024 * 1024:
            return [], '图片太大，请上传 10MB 以内的清晰原图。'
        data_url, mime_type, compress_error = _ai_prepare_vision_image(data_url, mime_type)
        if compress_error:
            return [], compress_error
        images.append({'name': name, 'mime_type': mime_type, 'data_url': data_url})
    return images, ''


def _ai_prepare_vision_image(data_url, mime_type):
    try:
        _header, b64_data = data_url.split(',', 1)
        image_bytes = base64.b64decode(b64_data, validate=True)
    except Exception:
        return data_url, mime_type, '图片 base64 数据不正确，请重新上传。'

    if len(image_bytes) <= 350 * 1024 and mime_type in {'image/jpeg', 'image/png', 'image/webp'}:
        return data_url, mime_type, ''

    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(image_bytes)) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode not in ('RGB', 'L'):
                background = Image.new('RGB', image.size, 'white')
                if image.mode in ('RGBA', 'LA'):
                    background.paste(image.convert('RGBA'), mask=image.convert('RGBA').split()[-1])
                    image = background
                else:
                    image = image.convert('RGB')
            elif image.mode == 'L':
                image = image.convert('RGB')

            max_side = 1800
            if max(image.size) > max_side:
                image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

            output = io.BytesIO()
            image.save(output, format='JPEG', quality=86, optimize=True)
            compressed = output.getvalue()
            if len(compressed) > 2 * 1024 * 1024:
                if max(image.size) > 1600:
                    image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                image.save(output, format='JPEG', quality=80, optimize=True)
                compressed = output.getvalue()
    except Exception as exc:
        _logger.warning('AI image compression failed: %s', exc)
        return data_url, mime_type, ''

    compressed_url = 'data:image/jpeg;base64,' + base64.b64encode(compressed).decode('ascii')
    return compressed_url, 'image/jpeg', ''


def _ai_normalize_file_attachments(raw_files):
    """BUG-2026-10-07-009：解析 App 上传的文件（Excel/PDF），提取文本内容。
    返回 (file_texts, error)：file_texts 是 [{'name': 'xxx.xlsx', 'text': '...'}] 列表。
    """
    if not isinstance(raw_files, list):
        return [], ''
    if len(raw_files) > 3:
        return [], '一次最多上传 3 个文件。'
    file_texts = []
    for item in raw_files:
        if not isinstance(item, dict):
            return [], '附件格式不正确。'
        data_url = str(item.get('data_url') or '').strip()
        name = str(item.get('name') or '文件').strip()[:80]
        if not data_url.startswith('data:') or ';base64,' not in data_url:
            return [], '文件格式不正确。'
        try:
            _header, b64_data = data_url.split(',', 1)
            file_bytes = base64.b64decode(b64_data, validate=True)
        except Exception:
            return [], f'文件「{name}」base64 数据不正确。'
        if len(file_bytes) > 10 * 1024 * 1024:
            return [], f'文件「{name}」太大，请上传 10MB 以内的文件。'

        # 按扩展名解析
        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        if ext in {'xlsx', 'xls'}:
            text = _ai_parse_excel_bytes(file_bytes, name)
        elif ext == 'pdf':
            text = _ai_parse_pdf_bytes(file_bytes, name)
        elif ext in {'txt', 'csv'}:
            try:
                text = file_bytes.decode('utf-8-sig')
            except UnicodeDecodeError:
                return [], f'文件「{name}」编码无效，请另存为 UTF-8。'
        else:
            return [], f'不支持的文件类型「{ext}」，请上传 Excel、PDF、TXT 或 CSV。'

        if not text.strip() or '\x00' in text:
            return [], f'文件「{name}」未能提取有效文字，请检查格式或上传清晰图片。'
        if len(text) > 5000 or sum(len(f['text']) for f in file_texts) + len(text) > 5000:
            return [], '附件正文合计超过 5000 字，请分批上传，本次未处理附件。'
        file_texts.append({'name': name, 'text': text})
    return file_texts, ''


def _ai_parse_excel_bytes(file_bytes, name):
    """解析 Excel 文件，提取所有 sheet 的文本"""
    try:
        import openpyxl
        from io import BytesIO
        wb = openpyxl.load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
        texts = []
        size = 0
        for sheet in wb.worksheets:
            texts.append(f'## Sheet: {sheet.title}')
            for row in sheet.iter_rows(values_only=True):
                row_text = ' | '.join(str(cell) if cell is not None else '' for cell in row)
                if row_text.strip(' |'):
                    texts.append(row_text)
                    size += len(row_text)
                    if size > 5000:
                        wb.close()
                        return '\n'.join(texts)
        wb.close()
        if all(line.startswith('## Sheet:') for line in texts):
            return ''
        return '\n'.join(texts)
    except Exception as e:
        _logger.warning(f'解析 Excel {name} 失败: {e}')
        return ''


def _ai_parse_pdf_bytes(file_bytes, name):
    """解析 PDF 文件，提取文本"""
    try:
        import pypdf
        from io import BytesIO
        reader = pypdf.PdfReader(BytesIO(file_bytes))
        texts = []
        for page in reader.pages:
            text = page.extract_text()
            if text:
                texts.append(text)
        return '\n'.join(texts)
    except Exception as e:
        _logger.warning(f'解析 PDF {name} 失败: {e}')
        return ''


def _attachment_question(message, files):
    file_context = '\n\n'.join([f'# 文件「{f["name"]}」内容：\n{f["text"]}' for f in files])
    return f'{file_context}\n\n# 用户问题：\n{message}'
