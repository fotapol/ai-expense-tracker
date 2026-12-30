import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:intl/intl.dart';

import '../core/api_client.dart';
import '../core/app_navigation.dart';
import '../core/launch_error_copy.dart';
import '../core/localized_dates.dart';
import '../core/redesign_system.dart';
import '../l10n/app_localizations.dart';
import 'settings_detail_scaffold.dart';

const _maxFileBytes = 16 * 1024 * 1024;

enum _ImportFormat {
  tracker(['.json'], fixedName: 'AI Expense Tracker'),
  moneyManager(
    ['.mmbackup'],
    fixedName: 'Money Manager (Orange Dog)',
    source: 'money_manager',
  ),
  csv(
    ['.csv'],
    l10nKey: 'data_import_format_csv',
    source: 'csv',
    supportsAiCategorize: true,
  ),
  excel(
    ['.xlsx'],
    l10nKey: 'data_import_format_xlsx',
    source: 'xlsx',
    supportsAiCategorize: true,
  ),
  ofx(
    ['.ofx', '.qfx'],
    l10nKey: 'data_import_format_ofx',
    source: 'ofx',
    supportsAiCategorize: true,
  ),
  pdf(
    ['.pdf'],
    l10nKey: 'data_import_format_pdf',
    source: 'pdf',
    supportsAiCategorize: true,
  );

  const _ImportFormat(
    this.extensions, {
    this.fixedName,
    this.l10nKey,
    this.source,
    this.supportsAiCategorize = false,
  });

  final List<String> extensions;
  final String? fixedName;
  final String? l10nKey;
  final String? source;
  final bool supportsAiCategorize;

  String get extensionLabel => extensions.join(', ');

  String displayName(BuildContext context) {
    return fixedName ?? context.tr(l10nKey!);
  }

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
    return NumberFormat.currency(
      locale: Localizations.localeOf(context).toLanguageTag(),
      name: code,
      symbol: code,
      decimalDigits: 2,
    ).format(value);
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

  Widget _count(String key, int value) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 4),
    child: Row(
      children: [
        Expanded(child: Text(context.tr(key))),
        const SizedBox(width: 12),
        Text(
          MaterialLocalizations.of(context).formatDecimal(value),
          style: const TextStyle(fontWeight: FontWeight.w700),
        ),
      ],
    ),
  );

  Widget _preview(_SelectedImport selection) {
    final theme = Theme.of(context);
    final supportsAi = _ImportFormat.supportsAiForSource(selection.source);
    final formatBadge = supportsAi
        ? _formatBadgeLabel(selection.source, selection.detectedFormat)
        : null;
    final accentTone = ShellStyles.accentTone(context);
    return SettingsDetailCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 6,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(selection.name, style: theme.textTheme.titleMedium),
              if (formatBadge != null)
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 4,
                  ),
                  decoration: BoxDecoration(
                    color: accentTone.container,
                    borderRadius: BorderRadius.circular(10),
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
          _count('data_import_new_count', selection.newExpenses),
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
            Text(
              context.tr('data_import_expenses_only'),
              style: theme.textTheme.bodySmall,
            ),
            for (final total in selection.totals.entries)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(
                  _amount(total.key, total.value),
                  style: theme.textTheme.titleMedium,
                ),
              ),
            for (final sample in selection.samples.cast<Map<String, dynamic>>())
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: Text(
                  [
                    if (sample['description'] case final String text) text,
                    if (selection.categoryName(sample['category_uid'])
                        case final String category)
                      category,
                    formatLocalizedDayMonthYear(
                      context,
                      _localNoon(sample['day'] as String),
                    ),
                    _amount(sample['currency'] as String, sample['amount']),
                  ].join(' · '),
                ),
              ),
          ],
        ],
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
                SettingsDetailCard(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text(context.tr('data_import_before_preview')),
                      const SizedBox(height: 8),
                      Wrap(
                        spacing: 6,
                        runSpacing: 6,
                        children: [
                          for (final format in _ImportFormat.values)
                            Container(
                              padding: const EdgeInsets.symmetric(
                                horizontal: 8,
                                vertical: 4,
                              ),
                              decoration: BoxDecoration(
                                color: ShellStyles.surfaceAlt(context),
                                borderRadius: BorderRadius.circular(8),
                                border: Border.all(
                                  color: ShellStyles.border(context),
                                ),
                              ),
                              child: Text(
                                '${format.displayName(context)} · ${format.extensionLabel}',
                                style: TextStyle(
                                  color: ShellStyles.textSecondary(context),
                                  fontSize: 11.5,
                                ),
                              ),
                            ),
                        ],
                      ),
                      const SizedBox(height: 8),
                      Text(
                        context.tr('data_import_backup_processing'),
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                      const SizedBox(height: 10),
                      Row(
                        children: [
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  context.tr('data_import_ai_categorize_title'),
                                  style: TextStyle(
                                    color: ShellStyles.textPrimary(context),
                                    fontSize: 14,
                                    fontWeight: FontWeight.w600,
                                  ),
                                ),
                                const SizedBox(height: 2),
                                Text(
                                  context.tr(
                                    'data_import_ai_categorize_subtitle',
                                  ),
                                  style: TextStyle(
                                    color: ShellStyles.textMuted(context),
                                    fontSize: 11.5,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 12),
                          Switch.adaptive(
                            key: const ValueKey(
                              'data-import-ai-categorize-toggle',
                            ),
                            value: _autoCategorize,
                            onChanged: _busy ? null : _toggleAutoCategorize,
                          ),
                        ],
                      ),
                      const SizedBox(height: 12),
                      OutlinedButton.icon(
                        onPressed: _busy ? null : _pickFile,
                        icon: const Icon(AppIcons.importData),
                        label: Text(context.tr('data_import_choose')),
                      ),
                    ],
                  ),
                ),
                if (_busy) ...[
                  const SizedBox(height: 16),
                  const LinearProgressIndicator(),
                ],
                if (error != null) ...[
                  const SizedBox(height: 16),
                  SettingsDetailCard(
                    child: Text(
                      error,
                      style: TextStyle(color: ShellStyles.error(context)),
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
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(context.tr('tools_import_success')),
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
