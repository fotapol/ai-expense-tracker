import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';

import '../core/api_client.dart';
import '../core/app_navigation.dart';
import '../core/launch_error_copy.dart';
import '../core/localized_dates.dart';
import '../core/money_formatter.dart';
import '../core/redesign_system.dart';
import '../l10n/app_localizations.dart';
import 'settings_detail_scaffold.dart';

const _maxFileBytes = 16 * 1024 * 1024;

enum _ImportFormat {
  tracker(['.json']),
  moneyManager(['.mmbackup'], source: 'money_manager'),
  csv(['.csv'], source: 'csv', supportsAiCategorize: true),
  excel(['.xlsx'], source: 'xlsx', supportsAiCategorize: true),
  ofx(['.ofx', '.qfx'], source: 'ofx', supportsAiCategorize: true),
  pdf(['.pdf'], source: 'pdf', supportsAiCategorize: true);

  const _ImportFormat(
    this.extensions, {
    this.source,
    this.supportsAiCategorize = false,
  });

  final List<String> extensions;
  final String? source;
  final bool supportsAiCategorize;

  static _ImportFormat? forFile(String filename) {
    final lower = filename.toLowerCase();
    for (final format in values) {
      for (final ext in format.extensions) {
        if (lower.endsWith(ext)) return format;
      }
    }
    return null;
  }

  static bool supportsAiForSource(String? source) {
    if (source == null) return false;
    for (final format in values) {
      if (format.source == source) return format.supportsAiCategorize;
    }
    return false;
  }
}

class _SelectedImport {
  const _SelectedImport({
    required this.name,
    required this.payload,
    required this.expenseCount,
    this.external = false,
    this.source,
    this.detectedFormat,
    this.alreadyImported = 0,
    this.skipped = 0,
    this.aiCategorizedCount = 0,
    this.uncategorizedCount = 0,
    this.totals = const {},
    this.samples = const [],
  });

  final String name;
  final Map<String, dynamic> payload;
  final int expenseCount;
  final bool external;
  final String? source;
  final String? detectedFormat;
  final int alreadyImported;
  final int skipped;
  final int aiCategorizedCount;
  final int uncategorizedCount;
  final Map<String, dynamic> totals;
  final List<dynamic> samples;

  int get newExpenses => expenseCount - alreadyImported;

  Map<String, dynamic> get payloadForSave {
    if (!external) return payload;
    return {
      ...payload,
      'expenses': [
        for (final expense
            in (payload['expenses'] as List).cast<Map<String, dynamic>>())
          {
            ...expense,
            'utc_offset_minutes': _localNoon(
              expense['day'] as String,
            ).timeZoneOffset.inMinutes,
          },
      ],
    };
  }

  String? categoryName(Object? uid) {
    if (uid == null) return null;
    for (final category in payload['categories'] as List) {
      if (category['uid'] == uid) return category['name'] as String;
    }
    return null;
  }
}

DateTime _localNoon(String value) {
  final day = DateTime.parse(value);
  return DateTime(day.year, day.month, day.day, 12);
}

class ImportDataScreen extends StatefulWidget {
  const ImportDataScreen({super.key});

  @override
  State<ImportDataScreen> createState() => _ImportDataScreenState();
}

class _ImportDataScreenState extends State<ImportDataScreen> {
  _SelectedImport? _selection;
  Map<String, dynamic>? _result;
  String? _error;
  bool _busy = false;
  bool _autoCategorize = false;
  Uint8List? _lastExternalBytes;
  String? _lastExternalName;
  String? _lastExternalSource;

  Future<Uint8List> _readFile(PlatformFile file) async {
    if (file.size > _maxFileBytes) throw const ExternalImportException(413);
    final content = file.bytes;
    if (content != null) {
      if (content.length > _maxFileBytes) {
        throw const ExternalImportException(413);
      }
      return content;
    }
    final path = file.path;
    if (path == null) throw const FormatException();
    final handle = await File(path).open();
    try {
      final bytes = await handle.read(_maxFileBytes + 1);
      if (bytes.length > _maxFileBytes) {
        throw const ExternalImportException(413);
      }
      return bytes;
    } finally {
      await handle.close();
    }
  }

  Future<_SelectedImport> _loadExternalPreview({
    required Uint8List bytes,
    required String fileName,
    required String source,
  }) async {
    final preview = await ApiClient.previewExternalImport(
      bytes,
      source,
      autoCategorize:
          _ImportFormat.supportsAiForSource(source) && _autoCategorize,
    );
    final plan = preview['plan'] as Map<String, dynamic>;
    return _SelectedImport(
      name: fileName,
      payload: plan,
      external: true,
      source: source,
      detectedFormat: preview['detected_format'] as String?,
      expenseCount: (plan['expenses'] as List).length,
      alreadyImported: preview['already_imported'] as int,
      skipped: preview['skipped'] as int,
      aiCategorizedCount: (preview['ai_categorized_count'] as int?) ?? 0,
      uncategorizedCount: (preview['uncategorized_count'] as int?) ?? 0,
      totals: preview['totals'] as Map<String, dynamic>,
      samples: preview['samples'] as List<dynamic>,
    );
  }

  Future<void> _toggleAutoCategorize(bool value) async {
    setState(() => _autoCategorize = value);
    final bytes = _lastExternalBytes;
    final name = _lastExternalName;
    final source = _lastExternalSource;
    if (bytes == null ||
        name == null ||
        !_ImportFormat.supportsAiForSource(source) ||
        _selection == null) {
      return;
    }
    final activeSource = source!;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final selection = await _loadExternalPreview(
        bytes: bytes,
        fileName: name,
        source: activeSource,
      );
      if (mounted) setState(() => _selection = selection);
    } catch (error) {
      if (mounted) setState(() => _error = _errorMessage(error, preview: true));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _pickFile() async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      // Custom extensions may have no registered MIME type on Android.
      final picked = await FilePicker.pickFiles(
        type: FileType.any,
        withData: false,
      );
      if (!mounted || picked == null || picked.files.isEmpty) return;
      setState(() {
        _selection = null;
        _result = null;
        _lastExternalBytes = null;
        _lastExternalName = null;
        _lastExternalSource = null;
      });
      final file = picked.files.single;
      final format = _ImportFormat.forFile(file.name);
      if (format == null) throw const FormatException();

      final bytes = await _readFile(file);
      if (!mounted) return;
      final source = format.source;
      final _SelectedImport selection;
      if (source != null) {
        _lastExternalBytes = bytes;
        _lastExternalName = file.name;
        _lastExternalSource = source;
        selection = await _loadExternalPreview(
          bytes: bytes,
          fileName: file.name,
          source: source,
        );
      } else {
        final text = utf8.decode(bytes, allowMalformed: true);
        final decoded = jsonDecode(
          text.startsWith('\uFEFF') ? text.substring(1) : text,
        );
        if (decoded is! Map<String, dynamic> ||
            (decoded['transactions'] is! List &&
                decoded['categories'] is! List)) {
          throw const FormatException();
        }
        selection = _SelectedImport(
          name: file.name,
          payload: decoded,
          expenseCount: (decoded['transactions'] as List?)?.length ?? 0,
        );
      }
      if (mounted) setState(() => _selection = selection);
    } catch (error) {
      if (mounted) setState(() => _error = _errorMessage(error, preview: true));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  String _errorMessage(Object error, {bool preview = false}) {
    final key = switch (error) {
      ExternalImportException(statusCode: 413) => 'data_import_large',
      ExternalImportException(statusCode: 422) when preview =>
        'data_import_invalid',
      FormatException() when preview => 'data_import_invalid',
      _ => 'data_import_failed',
    };
    return friendlyLaunchErrorMessage(
      error,
      fallback: context.tr(key),
      languageCode: Localizations.localeOf(context).languageCode,
    );
  }

  Future<void> _confirm(_SelectedImport selection) async {
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final payload = selection.payloadForSave;
      final result = selection.external
          ? await ApiClient.importExternalData(payload)
          : await ApiClient.importData(payload);
      final shouldRefresh = !selection.external || (result['imported'] as int? ?? 0) > 0;
      if (shouldRefresh) {
        notifyAppDataChanged();
      }
      if (!mounted) return;
      setState(() {
        _selection = null;
        _lastExternalBytes = null;
        _lastExternalName = null;
        _lastExternalSource = null;
        _result = result;
      });
    } catch (error) {
      if (mounted) setState(() => _error = _errorMessage(error));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  String _amount(String code, Object? raw) {
    final value = num.parse(raw.toString());
    return formatMoney(code, value);
  }

  String? _formatBadgeLabel(String? source, String? detectedFormat) {
    final isExcel = source == 'xlsx';
    return switch (detectedFormat) {
      'revolut' => isExcel ? 'Revolut Excel' : 'Revolut CSV',
      'wise' => isExcel ? 'Wise Excel' : 'Wise CSV',
      'n26' => isExcel ? 'N26 Excel' : 'N26 CSV',
      'monzo' => isExcel ? 'Monzo Excel' : 'Monzo CSV',
      'generic_csv' => context.tr('data_import_format_csv'),
      'excel_xlsx' => context.tr('data_import_format_xlsx'),
      'ofx' => 'OFX',
      'qfx' => 'QFX',
      'pdf_statement' => context.tr('data_import_format_pdf'),
      _ => null,
    };
  }

  Widget _count(String key, int value, {bool emphasize = false}) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 5),
    child: Row(
      children: [
        Expanded(
          child: Text(
            context.tr(key),
            style: TextStyle(
              color: emphasize
                  ? ShellStyles.textPrimary(context)
                  : ShellStyles.textSecondary(context),
              fontSize: 13.5,
              fontWeight: emphasize ? FontWeight.w600 : FontWeight.w500,
            ),
          ),
        ),
        const SizedBox(width: 12),
        Text(
          MaterialLocalizations.of(context).formatDecimal(value),
          style: TextStyle(
            color: emphasize
                ? ShellStyles.textPrimary(context)
                : ShellStyles.textSecondary(context),
            fontSize: 14,
            fontWeight: FontWeight.w700,
          ),
        ),
      ],
    ),
  );

  Widget _sampleRow(
    BuildContext context,
    _SelectedImport selection,
    Map<String, dynamic> sample,
  ) {
    final accentTone = ShellStyles.accentTone(context);
    final description = sample['description'] as String?;
    final category = selection.categoryName(sample['category_uid']);
    final formattedDate = formatLocalizedDayMonthYear(
      context,
      _localNoon(sample['day'] as String),
    );
    final formattedAmount = _amount(
      sample['currency'] as String,
      sample['amount'],
    );
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.center,
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  description?.isNotEmpty == true ? description! : '—',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    color: ShellStyles.textPrimary(context),
                    fontSize: 13.5,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                const SizedBox(height: 4),
                Wrap(
                  spacing: 6,
                  runSpacing: 4,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Text(
                      formattedDate,
                      style: TextStyle(
                        color: ShellStyles.textMuted(context),
                        fontSize: 11.5,
                      ),
                    ),
                    if (category != null)
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 7,
                          vertical: 2,
                        ),
                        decoration: BoxDecoration(
                          color: accentTone.container,
                          borderRadius: BorderRadius.circular(999),
                        ),
                        child: Text(
                          category,
                          style: TextStyle(
                            color: accentTone.foreground,
                            fontSize: 10.5,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ),
                  ],
                ),
              ],
            ),
          ),
          const SizedBox(width: 12),
          Text(
            formattedAmount,
            style: TextStyle(
              color: ShellStyles.textPrimary(context),
              fontSize: 13.5,
              fontWeight: FontWeight.w700,
            ),
          ),
        ],
      ),
    );
  }

  Widget _preview(_SelectedImport selection) {
    final theme = Theme.of(context);
    final supportsAi = _ImportFormat.supportsAiForSource(selection.source);
    final formatBadge = supportsAi
        ? _formatBadgeLabel(selection.source, selection.detectedFormat)
        : null;
    final accentTone = ShellStyles.accentTone(context);
    final samples = selection.samples.cast<Map<String, dynamic>>();
    return SettingsDetailCard(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Container(
                width: 36,
                height: 36,
                alignment: Alignment.center,
                decoration: BoxDecoration(
                  color: accentTone.container,
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: accentTone.border),
                ),
                child: Icon(
                  AppIcons.document,
                  size: 18,
                  color: accentTone.foreground,
                ),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Text(
                      selection.name,
                      style: theme.textTheme.titleMedium?.copyWith(
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    if (formatBadge != null)
                      Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 9,
                          vertical: 3,
                        ),
                        decoration: BoxDecoration(
                          color: accentTone.container,
                          borderRadius: BorderRadius.circular(999),
                          border: Border.all(color: accentTone.border),
                        ),
                        child: Text(
                          formatBadge,
                          style: TextStyle(
                            color: accentTone.foreground,
                            fontSize: 11,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ),
                  ],
                ),
              ),
            ],
          ),
          if (selection.external && selection.totals.isNotEmpty) ...[
            const SizedBox(height: 14),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                for (final total in selection.totals.entries)
                  Container(
                    padding: const EdgeInsets.symmetric(
                      horizontal: 12,
                      vertical: 7,
                    ),
                    decoration: BoxDecoration(
                      color: ShellStyles.surfaceAlt(context),
                      borderRadius: BorderRadius.circular(12),
                      border: Border.all(color: ShellStyles.border(context)),
                    ),
                    child: Text(
                      _amount(total.key, total.value),
                      style: TextStyle(
                        color: ShellStyles.textPrimary(context),
                        fontSize: 15,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                  ),
              ],
            ),
          ],
          const SizedBox(height: 14),
          Divider(height: 1, color: ShellStyles.border(context)),
          const SizedBox(height: 8),
          _count('data_import_new_count', selection.newExpenses, emphasize: true),
          if (selection.external) ...[
            _count('data_import_prev_count', selection.alreadyImported),
            _count('data_import_ignored_count', selection.skipped),
            if (selection.aiCategorizedCount > 0)
              _count(
                'data_import_ai_categorized_count',
                selection.aiCategorizedCount,
              ),
            if (supportsAi && selection.uncategorizedCount > 0)
              _count(
                'data_import_uncategorized_count',
                selection.uncategorizedCount,
              ),
            const SizedBox(height: 6),
            Text(
              context.tr('data_import_expenses_only'),
              style: theme.textTheme.bodySmall?.copyWith(
                color: ShellStyles.textMuted(context),
              ),
            ),
            if (samples.isNotEmpty) ...[
              const SizedBox(height: 12),
              Divider(height: 1, color: ShellStyles.border(context)),
              for (var i = 0; i < samples.length; i++) ...[
                _sampleRow(context, selection, samples[i]),
                if (i + 1 < samples.length)
                  Divider(height: 1, color: ShellStyles.border(context)),
              ],
            ],
          ],
        ],
      ),
    );
  }

  Widget _buildUploadCard(BuildContext context) {
    final accentTone = ShellStyles.accentTone(context);
    final extensions = [
      for (final format in _ImportFormat.values) ...format.extensions,
    ];
    return SettingsDetailCard(
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Center(
            child: Container(
              width: 52,
              height: 52,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                color: accentTone.container,
                borderRadius: BorderRadius.circular(16),
                border: Border.all(color: accentTone.border),
              ),
              child: Icon(
                AppIcons.importData,
                size: 24,
                color: accentTone.foreground,
              ),
            ),
          ),
          const SizedBox(height: 14),
          Text(
            context.tr('data_import_before_preview'),
            textAlign: TextAlign.center,
            style: TextStyle(
              color: ShellStyles.textSecondary(context),
              fontSize: 13.5,
              height: 1.4,
            ),
          ),
          const SizedBox(height: 14),
          Wrap(
            alignment: WrapAlignment.center,
            spacing: 6,
            runSpacing: 6,
            children: [
              for (final ext in extensions)
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 4,
                  ),
                  decoration: BoxDecoration(
                    color: ShellStyles.surfaceAlt(context),
                    borderRadius: BorderRadius.circular(999),
                    border: Border.all(color: ShellStyles.border(context)),
                  ),
                  child: Text(
                    ext,
                    style: TextStyle(
                      color: ShellStyles.textSecondary(context),
                      fontSize: 11.5,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 18),
          FilledButton.icon(
            onPressed: _busy ? null : _pickFile,
            style: FilledButton.styleFrom(
              minimumSize: const Size.fromHeight(48),
            ),
            icon: const Icon(AppIcons.importData, size: 18),
            label: Text(context.tr('data_import_choose')),
          ),
        ],
      ),
    );
  }

  Widget _buildAiCategorizeCard(BuildContext context) {
    final accentTone = ShellStyles.accentTone(context);
    return SettingsDetailCard(
      padding: EdgeInsets.zero,
      child: SettingsToggleRow(
        switchKey: const ValueKey('data-import-ai-categorize-toggle'),
        leading: Container(
          width: 34,
          height: 34,
          alignment: Alignment.center,
          decoration: BoxDecoration(
            color: accentTone.container,
            borderRadius: BorderRadius.circular(10),
          ),
          child: Icon(
            AppIcons.sparkles,
            size: 17,
            color: accentTone.foreground,
          ),
        ),
        title: context.tr('data_import_ai_categorize_title'),
        subtitle: context.tr('data_import_ai_categorize_subtitle'),
        value: _autoCategorize,
        enabled: !_busy,
        onChanged: _toggleAutoCategorize,
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final selection = _selection;
    final result = _result;
    final error = _error;
    return SettingsDetailScaffold(
      title: context.tr('tools_import_data'),
      body: Column(
        children: [
          Expanded(
            child: ListView(
              padding: const EdgeInsets.all(16),
              children: [
                _buildUploadCard(context),
                const SizedBox(height: 12),
                _buildAiCategorizeCard(context),
                if (_busy) ...[
                  const SizedBox(height: 16),
                  const LinearProgressIndicator(),
                ],
                if (error != null) ...[
                  const SizedBox(height: 16),
                  SettingsDetailCard(
                    child: Row(
                      children: [
                        Icon(
                          AppIcons.info,
                          size: 18,
                          color: ShellStyles.error(context),
                        ),
                        const SizedBox(width: 10),
                        Expanded(
                          child: Text(
                            error,
                            style: TextStyle(color: ShellStyles.error(context)),
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
                if (selection != null) ...[
                  const SizedBox(height: 16),
                  _preview(selection),
                ],
                if (result != null) ...[
                  const SizedBox(height: 16),
                  SettingsDetailCard(
                    padding: const EdgeInsets.all(16),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Icon(
                              AppIcons.checkCircle,
                              size: 18,
                              color: ShellStyles.success(context),
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                context.tr('tools_import_success'),
                                style: const TextStyle(
                                  fontWeight: FontWeight.w700,
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 8),
                        if (result['imported'] case final int count)
                          _count('data_import_added_count', count),
                        if (result['already_imported'] case final int count)
                          _count('data_import_prev_count', count),
                      ],
                    ),
                  ),
                ],
              ],
            ),
          ),
          if (selection != null)
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
              child: SizedBox(
                width: double.infinity,
                child: FilledButton(
                  style: FilledButton.styleFrom(
                    minimumSize: const Size.fromHeight(48),
                  ),
                  onPressed:
                      _busy || selection.external && selection.newExpenses <= 0
                      ? null
                      : () => _confirm(selection),
                  child: Text(context.tr('tools_import_data')),
                ),
              ),
            ),
        ],
      ),
    );
  }
}
