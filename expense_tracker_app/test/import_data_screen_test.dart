import 'dart:convert';

import 'package:expense_tracker_app/core/app_navigation.dart';
import 'package:expense_tracker_app/screens/import_data_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'adaptive_interface_test.dart' as fixture;
import 'support/authenticated_api.dart';

void _pickFile(String name, Uint8List bytes) {
  const channel = MethodChannel('miguelruivo.flutter.plugins.filepicker');
  final messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
  messenger.setMockMethodCallHandler(channel, (method) async {
    expect(method.method, 'any');
    return [
      {'name': name, 'bytes': bytes, 'size': bytes.length},
    ];
  });
  addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
}

Future<void> _chooseFile(WidgetTester tester) async {
  fixture.phone(tester, width: 360);
  await tester.pumpWidget(
    fixture.app(const ImportDataScreen(), systemText: 1.3),
  );
  await tester.pumpAndSettle();
  final chooseButton = find.text('Choose file');
  await tester.scrollUntilVisible(
    chooseButton,
    200,
    scrollable: find.byType(Scrollable).first,
  );
  await tester.pumpAndSettle();
  await tester.tap(chooseButton);
  await tester.pumpAndSettle();
}

void main() {
  setUp(installAuthenticatedApiUser);

  testWidgets('renders compact extension chips without verbose app names', (
    tester,
  ) async {
    fixture.phone(tester, width: 360);
    await tester.pumpWidget(
      fixture.app(const ImportDataScreen(), systemText: 1.3),
    );
    await tester.pumpAndSettle();

    for (final ext in const [
      '.json',
      '.mmbackup',
      '.csv',
      '.xlsx',
      '.ofx',
      '.qfx',
      '.pdf',
    ]) {
      expect(find.text(ext), findsOneWidget);
    }
    expect(find.textContaining('Orange Dog'), findsNothing);
    expect(find.textContaining('AI Expense Tracker'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'Money Manager is previewed before its normalized expenses are saved',
    (tester) async {
      final bytes = Uint8List.fromList([8, 8, 8]);
      _pickFile('example.mmbackup', bytes);
      const expense = {
        'uid': 'expense-1',
        'day': '2026-06-18',
        'currency': 'EUR',
        'description': 'Sample expense',
        'amount': '24.50',
      };
      final requests = <http.Request>[];
      final initialRevision = appDataRevision.value;
      await http.runWithClient(
        () async {
          await _chooseFile(tester);
          expect(requests, hasLength(1));
          expect(requests.single.bodyBytes, bytes);
          expect(
            requests.single.url.queryParameters['source'],
            'money_manager',
          );
          final listScroll = find.byType(Scrollable).first;
          await tester.scrollUntilVisible(
            find.text('Expenses to import'),
            200,
            scrollable: listScroll,
          );
          expect(find.text('Expenses to import'), findsOneWidget);
          await tester.scrollUntilVisible(
            find.textContaining('Sample expense'),
            200,
            scrollable: listScroll,
          );
          expect(find.textContaining('Sample expense'), findsOneWidget);
          expect(find.text('Already imported'), findsOneWidget);
          expect(appDataRevision.value, initialRevision);
          final confirm = find.widgetWithText(FilledButton, 'Import Data');
          await tester.ensureVisible(confirm);
          await tester.tap(confirm);
          await tester.pumpAndSettle();

          expect(requests, hasLength(2));
          expect(requests.last.url.path, '/v1/data/external-import');
          final plan = jsonDecode(requests.last.body) as Map<String, dynamic>;
          final sent =
              (plan['expenses'] as List).single as Map<String, dynamic>;
          expect(sent['amount'], '24.50');
          expect(
            sent['utc_offset_minutes'],
            DateTime(2026, 6, 18, 12).timeZoneOffset.inMinutes,
          );
          await tester.scrollUntilVisible(
            find.text('Imported expenses'),
            200,
            scrollable: listScroll,
          );
          expect(find.text('Imported expenses'), findsOneWidget);
          expect(appDataRevision.value, initialRevision + 1);
          expect(tester.takeException(), isNull);
        },
        () => MockClient((request) async {
          requests.add(request);
          if (request.url.path.endsWith('/preview')) {
            return http.Response(
              jsonEncode({
                'plan': {
                  'source': 'money_manager',
                  'categories': [],
                  'expenses': [expense],
                },
                'already_imported': 0,
                'skipped': 1,
                'totals': {'EUR': '24.50'},
                'samples': [expense],
              }),
              200,
            );
          }
          return http.Response('{"imported":1,"already_imported":0}', 201);
        }),
      );
    },
  );

  testWidgets('native JSON still goes to the existing import endpoint', (
    tester,
  ) async {
    const payload = {'version': 1, 'categories': [], 'transactions': []};
    _pickFile(
      'export.json',
      Uint8List.fromList(utf8.encode(jsonEncode(payload))),
    );
    final requests = <http.Request>[];
    final initialRevision = appDataRevision.value;
    await http.runWithClient(
      () async {
        await _chooseFile(tester);
        expect(requests, isEmpty);
        final confirm = find.widgetWithText(FilledButton, 'Import Data');
        await tester.ensureVisible(confirm);
        await tester.tap(confirm);
        await tester.pumpAndSettle();
        expect(requests.single.url.path, '/v1/data/import');
        expect(jsonDecode(requests.single.body), payload);
        await tester.scrollUntilVisible(
          find.text('Data imported successfully.'),
          200,
          scrollable: find.byType(Scrollable).first,
        );
        expect(find.text('Data imported successfully.'), findsOneWidget);
        expect(appDataRevision.value, initialRevision + 1);
      },
      () => MockClient((request) async {
        requests.add(request);
        return http.Response('{"message":"Import successful"}', 201);
      }),
    );
  });

  testWidgets(
    'CSV bank statement previews detected format and supports toggling AI categorization',
    (tester) async {
      final csvBytes = Uint8List.fromList(
        utf8.encode(
          'Date,Description,Amount,Currency\n2026-06-18,Lidl,-24.50,EUR\n',
        ),
      );
      _pickFile('revolut_june.csv', csvBytes);
      const expenseWithoutCategory = {
        'uid': 'csv-1',
        'day': '2026-06-18',
        'currency': 'EUR',
        'description': 'Lidl',
        'amount': '24.50',
      };
      const expenseWithCategory = {
        'uid': 'csv-1',
        'day': '2026-06-18',
        'currency': 'EUR',
        'description': 'Lidl',
        'amount': '24.50',
        'category_uid': 'ai-cat-food',
      };

      final requests = <http.Request>[];
      final initialRevision = appDataRevision.value;
      await http.runWithClient(
        () async {
          await _chooseFile(tester);
          expect(requests, hasLength(1));
          expect(requests.single.url.queryParameters['source'], 'csv');
          expect(
            requests.single.url.queryParameters.containsKey('auto_categorize'),
            isFalse,
          );
          final listScroll = find.byType(Scrollable).first;
          await tester.scrollUntilVisible(
            find.text('Revolut CSV'),
            200,
            scrollable: listScroll,
          );
          expect(find.text('Revolut CSV'), findsOneWidget);
          await tester.scrollUntilVisible(
            find.text('Uncategorized expenses'),
            200,
            scrollable: listScroll,
          );
          expect(find.text('Uncategorized expenses'), findsOneWidget);

          // Enable AI categorization toggle -> re-runs preview with auto_categorize=true.
          final toggle = find.byKey(
            const ValueKey('data-import-ai-categorize-toggle'),
          );
          await tester.scrollUntilVisible(
            toggle,
            -200,
            scrollable: listScroll,
          );
          await tester.pumpAndSettle();
          await tester.tap(toggle);
          await tester.pumpAndSettle();

          expect(requests, hasLength(2));
          expect(
            requests.last.url.queryParameters['auto_categorize'],
            'true',
          );
          await tester.scrollUntilVisible(
            find.text('Categorized with AI'),
            200,
            scrollable: listScroll,
          );
          expect(find.text('Categorized with AI'), findsOneWidget);
          await tester.scrollUntilVisible(
            find.textContaining('Food'),
            200,
            scrollable: listScroll,
          );
          expect(find.textContaining('Food'), findsOneWidget);

          // Confirm import.
          final confirm = find.widgetWithText(FilledButton, 'Import Data');
          await tester.ensureVisible(confirm);
          await tester.tap(confirm);
          await tester.pumpAndSettle();

          expect(requests, hasLength(3));
          expect(requests.last.url.path, '/v1/data/external-import');
          expect(appDataRevision.value, initialRevision + 1);
          expect(tester.takeException(), isNull);
        },
        () => MockClient((request) async {
          requests.add(request);
          if (request.url.path.endsWith('/preview')) {
            final useAi = request.url.queryParameters['auto_categorize'] == 'true';
            return http.Response(
              jsonEncode({
                'plan': {
                  'source': 'csv',
                  'categories': useAi
                      ? [
                          {'uid': 'ai-cat-food', 'name': 'Food'},
                        ]
                      : [],
                  'expenses': [
                    useAi ? expenseWithCategory : expenseWithoutCategory,
                  ],
                },
                'already_imported': 0,
                'skipped': 0,
                'detected_format': 'revolut',
                'ai_categorized_count': useAi ? 1 : 0,
                'uncategorized_count': useAi ? 0 : 1,
                'totals': {'EUR': '24.50'},
                'samples': [
                  useAi ? expenseWithCategory : expenseWithoutCategory,
                ],
              }),
              200,
            );
          }
          return http.Response('{"imported":1,"already_imported":0}', 201);
        }),
      );
    },
  );

  for (final testCase in const [
    (
      file: 'statement.xlsx',
      source: 'xlsx',
      detectedFormat: 'excel_xlsx',
      badge: 'Excel spreadsheet',
    ),
    (
      file: 'bank_export.ofx',
      source: 'ofx',
      detectedFormat: 'ofx',
      badge: 'OFX',
    ),
    (
      file: 'card_export.qfx',
      source: 'ofx',
      detectedFormat: 'qfx',
      badge: 'QFX',
    ),
    (
      file: 'june_statement.pdf',
      source: 'pdf',
      detectedFormat: 'pdf_statement',
      badge: 'PDF bank statement',
    ),
  ]) {
    testWidgets(
      'routes ${testCase.file} to source=${testCase.source} and supports AI categorization',
      (tester) async {
        final rawBytes = Uint8List.fromList([1, 2, 3, 4]);
        _pickFile(testCase.file, rawBytes);
        const expense = {
          'uid': 'ext-1',
          'day': '2026-06-18',
          'currency': 'EUR',
          'description': 'Coffee House',
          'amount': '5.50',
        };
        final requests = <http.Request>[];
        await http.runWithClient(
          () async {
            await _chooseFile(tester);
            expect(requests, hasLength(1));
            expect(
              requests.single.url.queryParameters['source'],
              testCase.source,
            );
            final listScroll = find.byType(Scrollable).first;
            await tester.scrollUntilVisible(
              find.text(testCase.badge),
              200,
              scrollable: listScroll,
            );
            expect(find.text(testCase.badge), findsAtLeastNWidgets(1));

            final toggle = find.byKey(
              const ValueKey('data-import-ai-categorize-toggle'),
            );
            await tester.scrollUntilVisible(
              toggle,
              -200,
              scrollable: listScroll,
            );
            await tester.pumpAndSettle();
            await tester.tap(toggle);
            await tester.pumpAndSettle();

            expect(requests, hasLength(2));
            expect(
              requests.last.url.queryParameters['source'],
              testCase.source,
            );
            expect(
              requests.last.url.queryParameters['auto_categorize'],
              'true',
            );
            expect(tester.takeException(), isNull);
          },
          () => MockClient((request) async {
            requests.add(request);
            final useAi =
                request.url.queryParameters['auto_categorize'] == 'true';
            return http.Response(
              jsonEncode({
                'plan': {
                  'source': testCase.source,
                  'categories': useAi
                      ? [
                          {'uid': 'ai-cat-food', 'name': 'Food'},
                        ]
                      : [],
                  'expenses': [expense],
                },
                'already_imported': 0,
                'skipped': 0,
                'detected_format': testCase.detectedFormat,
                'ai_categorized_count': useAi ? 1 : 0,
                'uncategorized_count': useAi ? 0 : 1,
                'totals': {'EUR': '5.50'},
                'samples': [expense],
              }),
              200,
            );
          }),
        );
      },
    );
  }
}
