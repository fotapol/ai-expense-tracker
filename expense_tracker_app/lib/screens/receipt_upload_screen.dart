import 'dart:async';
import 'dart:io';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../core/api_client.dart';
import '../core/launch_error_copy.dart';
import '../core/receipt_document_scanner.dart';
import '../core/receipt_image_selection.dart';
import '../core/receipt_upload_flow.dart';
import '../core/redesign_system.dart';
import '../core/session_invalidation.dart';
import '../l10n/app_localizations.dart';
import 'transaction_edit_screen.dart';

/// Receipt upload screen implementing the full presigned-URL upload flow:
/// pick image -> create receipt -> PUT to storage -> confirm -> poll until done.
class ReceiptUploadScreen extends StatefulWidget {
  const ReceiptUploadScreen({super.key, this.initialSelection, this.scanner});

  final ReceiptImageSelection? initialSelection;
  final ReceiptScanner? scanner;

  @override
  State<ReceiptUploadScreen> createState() => _ReceiptUploadScreenState();
}

class _ReceiptUploadScreenState extends State<ReceiptUploadScreen> {
  ReceiptImageSelection? _selection;
  String _status = 'idle'; // idle | uploading | processing | failed
  String? _receiptId;
  String? _error;
  double _progress = 0;
  int _processingPollAttempts = 0;
  bool _isScanning = false;

  final ImagePicker _picker = ImagePicker();
  late final ReceiptScanner _scanner;

  bool get _isUploadingOrProcessing =>
      _status == 'uploading' || _status == 'processing';

  bool get _isBusy => _isScanning || _isUploadingOrProcessing;

  @override
  void initState() {
    super.initState();
    _selection = widget.initialSelection;
    _scanner = widget.scanner ?? ReceiptDocumentScannerService();
  }

  @override
  void dispose() {
    if (!_isUploadingOrProcessing) {
      unawaited(_cleanupSelectionFiles(_selection));
    }
    super.dispose();
  }

  String _friendlyUploadError(Object error) {
    return friendlyLaunchErrorMessage(
      error,
      fallback: context.tr('error_receipt_extraction_failed'),
    );
  }

  String _processingHeadline() {
    switch (_status) {
      case 'uploading':
        return context.tr('upload_status_uploading');
      case 'processing':
        return context.tr('upload_status_processing');
      default:
        return context.tr('quick_scan_with_ai_review');
    }
  }

  String _processingBody() {
    switch (_status) {
      case 'uploading':
        return context.tr('upload_status_uploading');
      case 'processing':
        return context.tr('upload_status_processing');
      default:
        return context.tr('home_start_subtitle');
    }
  }

  int _currentProcessingStage() {
    switch (_status) {
      case 'uploading':
        return 0;
      case 'processing':
        return _processingPollAttempts < 2 ? 1 : 2;
      default:
        return -1;
    }
  }

  Widget _buildProcessingStep({
    required int stepIndex,
    required String title,
    required String body,
  }) {
    final currentStep = _currentProcessingStage();
    final isComplete = currentStep > stepIndex;
    final isActive = currentStep == stepIndex;
    final accent = ShellStyles.accent(context);
    final muted = ShellStyles.border(context);

    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Container(
          width: 24,
          height: 24,
          alignment: Alignment.center,
          decoration: BoxDecoration(
            color: isComplete || isActive
                ? accent.withAlpha(isComplete ? 255 : 24)
                : Colors.transparent,
            shape: BoxShape.circle,
            border: Border.all(color: isComplete || isActive ? accent : muted),
          ),
          child: isComplete
              ? Icon(
                  AppIcons.check,
                  size: 14,
                  color: Theme.of(context).colorScheme.onPrimary,
                )
              : Icon(
                  isActive ? AppIcons.ellipsis : AppIcons.circle,
                  size: 14,
                  color: isActive ? accent : ShellStyles.textMuted(context),
                ),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                title,
                style: TextStyle(
                  fontSize: ShellStyles.scaled(context, 13, min: 12, max: 14),
                  fontWeight: FontWeight.w700,
                  color: ShellStyles.textPrimary(context),
                ),
              ),
              const SizedBox(height: 2),
              Text(
                body,
                style: TextStyle(
                  height: 1.35,
                  fontSize: ShellStyles.scaled(context, 12, min: 11, max: 13),
                  color: ShellStyles.textMuted(context),
                ),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Future<void> _cleanupSelectionFiles(ReceiptImageSelection? selection) {
    return deleteReceiptTemporaryFiles(
      selection?.ownedTemporaryPaths ?? const <String>[],
    );
  }

  void _replaceSelection(ReceiptImageSelection selection) {
    final previousSelection = _selection;
    setState(() {
      _selection = selection;
      _status = 'idle';
      _error = null;
      _progress = 0;
      _processingPollAttempts = 0;
    });
    unawaited(_cleanupSelectionFiles(previousSelection));
  }

  Future<void> _scanReceipt() async {
    if (_isBusy) return;

    setState(() {
      _isScanning = true;
      _error = null;
    });

    try {
      final variants = await _scanner.scanReceipt();
      if (variants == null || !mounted) return;
      _replaceSelection(ReceiptImageSelection.fromScan(variants));
    } on ReceiptScannerUnavailableException {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(context.tr('upload_scanner_unavailable'))),
      );
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = context.tr('upload_scanner_failed');
      });
    } finally {
      if (mounted) {
        setState(() => _isScanning = false);
      }
    }
  }

  Future<void> _pickGalleryImage() async {
    if (_isBusy) return;

    try {
      final file = await _picker.pickImage(
        source: ImageSource.gallery,
        imageQuality: 90,
      );
      if (file != null) {
        final fileSizeBytes = await file.length();
        _replaceSelection(
          ReceiptImageSelection.fromPickedImage(
            imagePath: file.path,
            originalFilename: file.name,
            fileSizeBytes: fileSizeBytes,
            source: ReceiptImageSource.gallery,
          ),
        );
      }
    } catch (error) {
      setState(() {
        _error = _friendlyUploadError(
          context.tr('upload_pick_failed', params: {'error': error.toString()}),
        );
      });
    }
  }

  Future<void> _pickPdfReceipt() async {
    if (_isBusy) return;

    try {
      final picked = await FilePicker.pickFiles(
        type: FileType.custom,
        allowedExtensions: const ['pdf'],
        withData: false,
      );
      if (!mounted || picked == null || picked.files.isEmpty) return;
      final file = picked.files.single;
      final filePath = file.path ?? '';
      final fileBytes = file.bytes;
      if (filePath.isEmpty && fileBytes == null) {
        throw const ReceiptUploadValidationException(
          'The selected receipt file could not be read. Please choose another PDF.',
        );
      }
      final fileSizeBytes = fileBytes != null
          ? fileBytes.length
          : await File(filePath).length();
      // Validate extension & file size immediately before showing preview.
      prepareReceiptUpload(
        filename: file.name,
        fileSizeBytes: fileSizeBytes,
      );
      if (!mounted) return;
      _replaceSelection(
        ReceiptImageSelection.fromPickedPdf(
          filePath: filePath,
          originalFilename: file.name,
          fileSizeBytes: fileSizeBytes,
          fileBytes: fileBytes,
        ),
      );
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _error = formatReceiptUploadError(error);
      });
    }
  }

  String _formatFileSize(int bytes) {
    if (bytes >= 1024 * 1024) {
      return '${(bytes / (1024 * 1024)).toStringAsFixed(1)} MB';
    }
    final kb = (bytes / 1024).ceil();
    return '$kb KB';
  }

  Future<void> _startUpload() async {
    if (!canStartReceiptUpload(
      hasPickedFile: _selection != null,
      status: _status,
    )) {
      return;
    }
    final selection = _selection!;

    setState(() {
      _status = 'uploading';
      _progress = 0;
      _error = null;
      _processingPollAttempts = 0;
    });

    try {
      final filename = selection.uploadFilename;
      final Uint8List fileBytes;
      final int fileSizeBytes;
      if (selection.uploadBytes != null) {
        fileBytes = selection.uploadBytes!;
        fileSizeBytes = fileBytes.length;
      } else {
        final uploadFile = File(selection.uploadImagePath);
        fileSizeBytes = await uploadFile.length();
        fileBytes = await uploadFile.readAsBytes();
      }
      final upload = prepareReceiptUpload(
        filename: filename,
        fileSizeBytes: fileSizeBytes,
      );

      setState(() => _progress = 0.1);

      final createResult = await ApiClient.createReceipt(
        mimeType: upload.mimeType,
        originalFilename: upload.filename,
      );
      _receiptId = createResult['receipt_id'];
      final uploadUrl = createResult['upload_url'] as String;
      final requiredHeaders = Map<String, String>.from(
        createResult['required_headers'] as Map,
      );

      setState(() => _progress = 0.3);

      await ApiClient.uploadToPresignedUrl(
        uploadUrl: uploadUrl,
        fileBytes: fileBytes,
        requiredHeaders: requiredHeaders,
      );

      setState(() => _progress = 0.6);

      await ApiClient.confirmUpload(_receiptId!);

      setState(() {
        _status = 'processing';
        _progress = 0.7;
      });

      await _pollReceiptStatus();
    } catch (error) {
      if (await maybeHandleExpiredSession(error)) return;
      setState(() {
        _status = 'failed';
        _error = formatReceiptUploadError(error);
      });
    }
  }

  Future<void> _pollReceiptStatus() async {
    const maxAttempts = 60;
    for (int i = 0; i < maxAttempts; i++) {
      await Future.delayed(const Duration(seconds: 2));

      if (!mounted) return;
      _processingPollAttempts = i + 1;

      try {
        final data = await ApiClient.getReceiptStatus(_receiptId!);
        if (!mounted) return;
        final decision = interpretReceiptPollingPayload(
          data,
          missingTransactionMessage: context.tr('upload_extraction_failed'),
          extractionFailedFallback: context.tr(
            'error_receipt_extraction_failed',
          ),
        );

        if (decision.action == ReceiptPollingAction.completed) {
          if (!mounted) return;
          await _cleanupSelectionFiles(_selection);
          if (!mounted) return;
          Navigator.pushReplacement(
            context,
            MaterialPageRoute(
              builder: (context) =>
                  TransactionEditScreen(transactionId: decision.transactionId!),
            ),
          );
          return;
        }

        if (decision.action == ReceiptPollingAction.failed) {
          setState(() {
            _status = 'failed';
            _error = decision.errorMessage;
          });
          return;
        }

        setState(() {
          _progress = 0.7 + (0.25 * (i / maxAttempts));
        });
      } catch (error) {
        if (await maybeHandleExpiredSession(error)) return;
        final permanentMessage = permanentReceiptPollingErrorMessage(error);
        if (permanentMessage != null) {
          setState(() {
            _status = 'failed';
            _error = permanentMessage;
          });
          return;
        }
        if (kDebugMode) {
          debugPrint('Transient poll error: $error');
        }
      }
    }

    if (mounted) {
      setState(() {
        _status = 'failed';
        _error = context.tr('upload_timed_out');
      });
    }
  }

  void _clearFailure({bool keepSelection = true}) {
    final previousSelection = keepSelection ? null : _selection;
    setState(() {
      _status = 'idle';
      _error = null;
      _progress = 0;
      _processingPollAttempts = 0;
      if (!keepSelection) {
        _selection = null;
      }
    });
    unawaited(_cleanupSelectionFiles(previousSelection));
  }

  Widget _buildIntroCard() {
    return Container(
      padding: EdgeInsets.all(
        ShellStyles.scaled(context, 18, min: 16, max: 20),
      ),
      decoration: ShellStyles.cardDecoration(
        context,
        radius: ShellStyles.scaled(context, 22, min: 20, max: 24),
        color: ShellStyles.surfaceAlt(context),
        withShadow: false,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            context.tr('quick_scan_with_ai_review'),
            style: TextStyle(
              color: ShellStyles.textPrimary(context),
              fontSize: ShellStyles.scaled(context, 18, min: 16, max: 20),
              fontWeight: FontWeight.w800,
            ),
          ),
          const SizedBox(height: 8),
          Text(
            context.tr('receipts_empty_body'),
            style: TextStyle(
              color: ShellStyles.textMuted(context),
              fontSize: ShellStyles.scaled(context, 13, min: 12, max: 14),
              height: 1.45,
            ),
          ),
          SizedBox(height: ShellStyles.scaled(context, 14, min: 12, max: 16)),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              _buildHintPill(context.tr('upload_hint_full_receipt')),
              _buildHintPill(context.tr('upload_hint_good_lighting')),
              _buildHintPill(context.tr('upload_hint_size_limit')),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildHintPill(String label) {
    return Container(
      padding: EdgeInsets.symmetric(
        horizontal: ShellStyles.scaled(context, 10, min: 8, max: 12),
        vertical: ShellStyles.scaled(context, 7, min: 6, max: 8),
      ),
      decoration: BoxDecoration(
        color: ShellStyles.surface(context),
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: ShellStyles.border(context)),
      ),
      child: Text(
        label,
        style: TextStyle(
          color: ShellStyles.textPrimary(context),
          fontSize: ShellStyles.scaled(context, 11, min: 10, max: 12),
          fontWeight: FontWeight.w600,
        ),
      ),
    );
  }

  Widget _buildPreviewCard() {
    final radius = BorderRadius.circular(
      ShellStyles.scaled(context, 24, min: 20, max: 26),
    );

    return Container(
      decoration: ShellStyles.cardDecoration(
        context,
        radius: ShellStyles.scaled(context, 24, min: 20, max: 26),
        color: ShellStyles.surface(context),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          ClipRRect(
            borderRadius: radius,
            child: Container(
              constraints: BoxConstraints(
                minHeight: ShellStyles.scaled(context, 220, min: 200, max: 260),
              ),
              width: double.infinity,
              color: ShellStyles.surfaceAlt(context),
              child: _selection == null
                  ? Padding(
                      padding: EdgeInsets.all(
                        ShellStyles.scaled(context, 22, min: 18, max: 24),
                      ),
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Container(
                            width: ShellStyles.scaled(
                              context,
                              62,
                              min: 56,
                              max: 68,
                            ),
                            height: ShellStyles.scaled(
                              context,
                              62,
                              min: 56,
                              max: 68,
                            ),
                            alignment: Alignment.center,
                            decoration: ShellStyles.iconBadgeDecoration(
                              context,
                              color: ShellStyles.surface(context),
                              radius: ShellStyles.scaled(
                                context,
                                20,
                                min: 18,
                                max: 22,
                              ),
                            ),
                            child: Icon(
                              AppIcons.camera,
                              size: ShellStyles.scaled(
                                context,
                                28,
                                min: 24,
                                max: 30,
                              ),
                              color: ShellStyles.accent(context),
                            ),
                          ),
                          SizedBox(
                            height: ShellStyles.scaled(
                              context,
                              14,
                              min: 12,
                              max: 16,
                            ),
                          ),
                          Text(
                            context.tr('tools_scan_receipt'),
                            textAlign: TextAlign.center,
                            style: TextStyle(
                              color: ShellStyles.textPrimary(context),
                              fontSize: ShellStyles.scaled(
                                context,
                                17,
                                min: 15,
                                max: 19,
                              ),
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                          const SizedBox(height: 8),
                          Text(
                            context.tr('receipts_empty_body'),
                            textAlign: TextAlign.center,
                            style: TextStyle(
                              color: ShellStyles.textMuted(context),
                              fontSize: ShellStyles.scaled(
                                context,
                                13,
                                min: 12,
                                max: 14,
                              ),
                              height: 1.4,
                            ),
                          ),
                        ],
                      ),
                    )
                  : _selection!.isPdf
                  ? Padding(
                      padding: EdgeInsets.all(
                        ShellStyles.scaled(context, 24, min: 20, max: 28),
                      ),
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Container(
                            width: ShellStyles.scaled(
                              context,
                              64,
                              min: 56,
                              max: 70,
                            ),
                            height: ShellStyles.scaled(
                              context,
                              64,
                              min: 56,
                              max: 70,
                            ),
                            alignment: Alignment.center,
                            decoration: ShellStyles.iconBadgeDecoration(
                              context,
                              color: ShellStyles.accentTone(context).container,
                              radius: ShellStyles.scaled(
                                context,
                                20,
                                min: 18,
                                max: 22,
                              ),
                            ),
                            child: Icon(
                              AppIcons.document,
                              size: ShellStyles.scaled(
                                context,
                                30,
                                min: 26,
                                max: 32,
                              ),
                              color: ShellStyles.accentTone(context).foreground,
                            ),
                          ),
                          const SizedBox(height: 14),
                          Text(
                            _selection!.displayFilename ??
                                _selection!.uploadFilename,
                            textAlign: TextAlign.center,
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              color: ShellStyles.textPrimary(context),
                              fontSize: ShellStyles.scaled(
                                context,
                                15,
                                min: 14,
                                max: 17,
                              ),
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                          const SizedBox(height: 6),
                          Text(
                            'PDF · ${_formatFileSize(_selection!.uploadFileSizeBytes)}',
                            style: TextStyle(
                              color: ShellStyles.textMuted(context),
                              fontSize: ShellStyles.scaled(
                                context,
                                12.5,
                                min: 11.5,
                                max: 13.5,
                              ),
                              fontWeight: FontWeight.w600,
                            ),
                          ),
                        ],
                      ),
                    )
                  : Image.file(
                      File(_selection!.previewImagePath),
                      fit: BoxFit.cover,
                    ),
            ),
          ),
          Padding(
            padding: EdgeInsets.all(
              ShellStyles.scaled(context, 16, min: 14, max: 18),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  _selection == null
                      ? context.tr('transaction_receipt_photo_title')
                      : context.tr('upload_selected_title'),
                  style: TextStyle(
                    color: ShellStyles.textPrimary(context),
                    fontSize: ShellStyles.scaled(context, 15, min: 14, max: 16),
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 4),
                Text(
                  _selection == null
                      ? context.tr('upload_preview_empty_body')
                      : context.tr('upload_selected_body'),
                  style: TextStyle(
                    color: ShellStyles.textMuted(context),
                    fontSize: ShellStyles.scaled(context, 12, min: 11, max: 13),
                    height: 1.4,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildProcessingCard() {
    return Container(
      padding: EdgeInsets.all(
        ShellStyles.scaled(context, 20, min: 18, max: 22),
      ),
      decoration: ShellStyles.cardDecoration(
        context,
        radius: ShellStyles.scaled(context, 22, min: 20, max: 24),
        color: ShellStyles.surface(context),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              SizedBox(
                width: 28,
                height: 28,
                child: CircularProgressIndicator(
                  strokeWidth: 2.6,
                  value: _status == 'processing' ? null : _progress,
                  color: ShellStyles.accent(context),
                ),
              ),
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      _processingHeadline(),
                      style: TextStyle(
                        color: ShellStyles.textPrimary(context),
                        fontSize: ShellStyles.scaled(
                          context,
                          18,
                          min: 16,
                          max: 20,
                        ),
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    const SizedBox(height: 6),
                    Text(
                      _processingBody(),
                      style: TextStyle(
                        color: ShellStyles.textMuted(context),
                        fontSize: ShellStyles.scaled(
                          context,
                          13,
                          min: 12,
                          max: 14,
                        ),
                        height: 1.45,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
          SizedBox(height: ShellStyles.scaled(context, 18, min: 16, max: 20)),
          _buildProcessingStep(
            stepIndex: 0,
            title: context.tr('upload_receipt'),
            body: context.tr('upload_status_uploading'),
          ),
          const SizedBox(height: 12),
          _buildProcessingStep(
            stepIndex: 1,
            title: context.tr('read_totals_and_items'),
            body: context.tr('read_totals_and_items'),
          ),
          const SizedBox(height: 12),
          _buildProcessingStep(
            stepIndex: 2,
            title: context.tr('open_review'),
            body: context.tr('open_review'),
          ),
          const SizedBox(height: 16),
          LinearProgressIndicator(
            value: _progress,
            color: ShellStyles.accent(context),
          ),
        ],
      ),
    );
  }

  Widget _buildScannerProgressCard() {
    return Container(
      padding: EdgeInsets.all(
        ShellStyles.scaled(context, 18, min: 16, max: 20),
      ),
      decoration: ShellStyles.cardDecoration(
        context,
        radius: ShellStyles.scaled(context, 20, min: 18, max: 22),
        color: ShellStyles.surface(context),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 28,
            height: 28,
            child: CircularProgressIndicator(
              strokeWidth: 2.6,
              color: ShellStyles.accent(context),
            ),
          ),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  context.tr('upload_status_preparing_scan'),
                  style: TextStyle(
                    color: ShellStyles.textPrimary(context),
                    fontSize: ShellStyles.scaled(context, 16, min: 15, max: 18),
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  context.tr('upload_status_preparing_scan_body'),
                  style: TextStyle(
                    color: ShellStyles.textMuted(context),
                    fontSize: ShellStyles.scaled(context, 13, min: 12, max: 14),
                    height: 1.45,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildFailureCard() {
    return Container(
      padding: EdgeInsets.all(
        ShellStyles.scaled(context, 16, min: 14, max: 18),
      ),
      decoration: BoxDecoration(
        color: ShellColors.softRed.withAlpha(10),
        borderRadius: BorderRadius.circular(
          ShellStyles.scaled(context, 20, min: 18, max: 22),
        ),
        border: Border.all(color: ShellColors.softRed.withAlpha(50)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(AppIcons.info, color: ShellColors.softRed, size: 22),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  context.tr('upload_try_again'),
                  style: TextStyle(
                    color: ShellStyles.textPrimary(context),
                    fontSize: ShellStyles.scaled(context, 15, min: 14, max: 16),
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  _error ?? context.tr('error_receipt_extraction_failed'),
                  style: TextStyle(
                    color: ShellStyles.textPrimary(context),
                    fontSize: ShellStyles.scaled(
                      context,
                      12.5,
                      min: 12,
                      max: 13.5,
                    ),
                    height: 1.45,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget? _buildBottomActionBar() {
    if (_isBusy) {
      return null;
    }

    final horizontalPadding = ShellStyles.scaled(context, 16, min: 14, max: 18);
    final verticalPadding = ShellStyles.scaled(context, 12, min: 10, max: 14);

    return SafeArea(
      top: false,
      child: Container(
        padding: EdgeInsets.fromLTRB(
          horizontalPadding,
          verticalPadding,
          horizontalPadding,
          verticalPadding,
        ),
        decoration: BoxDecoration(
          color: ShellStyles.surface(context),
          border: Border(top: BorderSide(color: ShellStyles.border(context))),
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (_selection == null) ...[
              if (_scanner.isSupported) ...[
                FilledButton.icon(
                  onPressed: _scanReceipt,
                  style: FilledButton.styleFrom(
                    minimumSize: Size.fromHeight(
                      ShellStyles.minTapTarget(context),
                    ),
                  ),
                  icon: const Icon(AppIcons.camera),
                  label: Text(context.tr('upload_camera')),
                ),
                const SizedBox(height: 10),
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: _pickGalleryImage,
                        style: OutlinedButton.styleFrom(
                          minimumSize: Size.fromHeight(
                            ShellStyles.minTapTarget(context),
                          ),
                        ),
                        icon: const Icon(AppIcons.images),
                        label: Text(
                          context.tr('upload_gallery'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: OutlinedButton.icon(
                        key: const ValueKey('upload-pdf-button'),
                        onPressed: _pickPdfReceipt,
                        style: OutlinedButton.styleFrom(
                          minimumSize: Size.fromHeight(
                            ShellStyles.minTapTarget(context),
                          ),
                        ),
                        icon: const Icon(AppIcons.document),
                        label: Text(
                          context.tr('upload_pdf'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                  ],
                ),
              ] else ...[
                FilledButton.icon(
                  onPressed: _pickGalleryImage,
                  style: FilledButton.styleFrom(
                    minimumSize: Size.fromHeight(
                      ShellStyles.minTapTarget(context),
                    ),
                  ),
                  icon: const Icon(AppIcons.images),
                  label: Text(context.tr('upload_gallery')),
                ),
                const SizedBox(height: 10),
                OutlinedButton.icon(
                  key: const ValueKey('upload-pdf-button'),
                  onPressed: _pickPdfReceipt,
                  style: OutlinedButton.styleFrom(
                    minimumSize: Size.fromHeight(
                      ShellStyles.minTapTarget(context),
                    ),
                  ),
                  icon: const Icon(AppIcons.document),
                  label: Text(context.tr('upload_pdf')),
                ),
              ],
            ] else ...[
              FilledButton.icon(
                onPressed:
                    canStartReceiptUpload(
                      hasPickedFile: _selection != null,
                      status: _status,
                    )
                    ? _startUpload
                    : null,
                style: FilledButton.styleFrom(
                  minimumSize: Size.fromHeight(
                    ShellStyles.minTapTarget(context),
                  ),
                ),
                icon: const Icon(AppIcons.cloudUpload),
                label: Text(context.tr('upload_action_extract')),
              ),
              const SizedBox(height: 10),
              if (_scanner.isSupported) ...[
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: _scanReceipt,
                        style: OutlinedButton.styleFrom(
                          minimumSize: Size.fromHeight(
                            ShellStyles.minTapTarget(context),
                          ),
                        ),
                        icon: const Icon(AppIcons.camera),
                        label: Text(
                          context.tr('upload_camera'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: _pickGalleryImage,
                        style: OutlinedButton.styleFrom(
                          minimumSize: Size.fromHeight(
                            ShellStyles.minTapTarget(context),
                          ),
                        ),
                        icon: const Icon(AppIcons.images),
                        label: Text(
                          context.tr('upload_gallery'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: OutlinedButton.icon(
                        key: const ValueKey('upload-pdf-button'),
                        onPressed: _pickPdfReceipt,
                        style: OutlinedButton.styleFrom(
                          minimumSize: Size.fromHeight(
                            ShellStyles.minTapTarget(context),
                          ),
                        ),
                        icon: const Icon(AppIcons.document),
                        label: Text(
                          context.tr('upload_pdf'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                  ],
                ),
              ] else ...[
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: _pickGalleryImage,
                        style: OutlinedButton.styleFrom(
                          minimumSize: Size.fromHeight(
                            ShellStyles.minTapTarget(context),
                          ),
                        ),
                        icon: const Icon(AppIcons.images),
                        label: Text(
                          context.tr('upload_gallery'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: OutlinedButton.icon(
                        key: const ValueKey('upload-pdf-button'),
                        onPressed: _pickPdfReceipt,
                        style: OutlinedButton.styleFrom(
                          minimumSize: Size.fromHeight(
                            ShellStyles.minTapTarget(context),
                          ),
                        ),
                        icon: const Icon(AppIcons.document),
                        label: Text(
                          context.tr('upload_pdf'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ),
                  ],
                ),
              ],
              if (_status == 'failed') ...[
                const SizedBox(height: 10),
                TextButton(
                  onPressed: () => _clearFailure(keepSelection: true),
                  child: Text(context.tr('keep_this_image_and_try_later')),
                ),
              ],
            ],
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: ShellStyles.background(context),
      appBar: AppBar(title: Text(context.tr('upload_title'))),
      bottomNavigationBar: _buildBottomActionBar(),
      body: SafeArea(
        top: false,
        child: ListView(
          padding: EdgeInsets.fromLTRB(
            ShellStyles.scaled(context, 16, min: 14, max: 18),
            ShellStyles.scaled(context, 16, min: 14, max: 18),
            ShellStyles.scaled(context, 16, min: 14, max: 18),
            ShellStyles.scaled(context, 24, min: 20, max: 28),
          ),
          children: [
            _buildIntroCard(),
            SizedBox(height: ShellStyles.scaled(context, 16, min: 14, max: 18)),
            _buildPreviewCard(),
            if (_isScanning) ...[
              SizedBox(
                height: ShellStyles.scaled(context, 16, min: 14, max: 18),
              ),
              _buildScannerProgressCard(),
            ],
            if (_status == 'uploading' || _status == 'processing') ...[
              SizedBox(
                height: ShellStyles.scaled(context, 16, min: 14, max: 18),
              ),
              _buildProcessingCard(),
            ],
            if (_error != null) ...[
              SizedBox(
                height: ShellStyles.scaled(context, 16, min: 14, max: 18),
              ),
              _buildFailureCard(),
            ],
          ],
        ),
      ),
    );
  }
}
