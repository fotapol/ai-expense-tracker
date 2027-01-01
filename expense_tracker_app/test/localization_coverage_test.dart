import 'package:expense_tracker_app/l10n/app_localizations.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  group('localization coverage', () {
    test('every supported locale resolves core runtime keys', () {
      const keys = <String>[
        'app_title',
        'filters_search_hint',
        'filters_amount',
        'filters_min_amount',
        'filters_max_amount',
        'filters_amount_hint',
        'filters_invalid_amount',
        'filters_invalid_range',
        'filters_choose_currency',
        'filters_currency',
        'filters_all_currencies',
        'filters_source',
        'filters_any_source',
        'filters_scanned',
        'filters_manual',
        'filters_imported',
        'filters_status',
        'filters_any_status',
        'filters_confirmed',

        'common_cancel',
        'common_delete',
        'common_retry',
        'common_error',
        'common_yes',
        'common_no',
        'common_filter',
        'period_custom',
        'common_clear_filters',
        'nav_home',
        'nav_receipts',
        'nav_tools',
        'nav_settings',
        'settings_title',
        'settings_language',
        'home_greeting_morning',
        'home_start_subtitle',
        'receipts_filter_needs_review',
        'receipts_history_total',
        'receipts_sort',
        'receipts_sort_newest',
        'receipts_sort_oldest',
        'receipts_sort_amount_desc',
        'receipts_sort_amount_asc',
        'receipts_sort_merchant_asc',
        'receipts_load_more',
        'receipts_loaded_total',
        'receipts_loaded_count',
        'receipts_amount_sort_hint',
        'duplicates_title',
        'duplicates_subtitle',
        'duplicates_exact',
        'duplicates_high',
        'duplicates_possible',
        'duplicates_reason_image',
        'duplicates_reason_total',
        'duplicates_reason_date',
        'duplicates_reason_nearby',
        'duplicates_reason_merchant',
        'duplicates_reason_items',
        'duplicates_reason_item_single',
        'upload_selected_title',
        'upload_selected_body',
        'duplicates_empty',
        'duplicates_error',
        'duplicates_stale',
        'duplicates_view_original',
        'duplicates_keep_selected',
        'duplicates_delete_confirm',
        'duplicates_keep_both',
        'duplicates_review',
        'duplicates_choose',
        'duplicates_banner',
        'duplicates_save_first',
        'upload_status_preparing_scan',
        'upload_status_preparing_scan_body',
        'upload_pdf',
        'transaction_review_receipt',
        'transaction_receipt_photo_title',
        'data_import_format_csv',
        'data_import_format_xlsx',
        'data_import_format_ofx',
        'data_import_format_pdf',
        'data_import_ai_categorize_title',
        'data_import_ai_categorize_subtitle',
        'data_import_ai_categorized_count',
        'data_import_uncategorized_count',
        'tools_price_watch',
        'tools_price_watch_subtitle',
        'price_watch_title',
        'price_watch_savings_heading',
        'price_watch_stores_title',
        'price_watch_history_title',
        'price_watch_cheapest_badge',
        'price_watch_empty_title',
      ];

      for (final locale in AppLocalizations.supportedLocales) {
        final localizations = AppLocalizations(locale);
        for (final key in keys) {
          expect(
            localizations.tr(key),
            isNot(key),
            reason:
                '${locale.languageCode} should provide a visible translation '
                'for $key.',
          );
        }
      }
    });

    test(
      'supported non-English locales do not fall back to English for critical screens',
      () {
        const keys = <String>[
          'home_start_subtitle',
          'home_review_count_plural',
          'home_smart_insights',
          'upload_status_preparing_scan',
          'upload_status_preparing_scan_body',
          'upload_pdf',
          'receipts_empty_body',
          'receipts_no_filter_matches',
          'period_custom',
          'receipts_history_load_error',
          'transaction_unsaved_changes_title',
          'transaction_unsaved_changes_body',
          'transaction_receipt_photo_title',
          'transaction_receipt_photo_subtitle',
          'transaction_warning_accepts_edits',
          'transaction_open_receipt_error',
          'duplicates_title',
          'duplicates_keep_both',
          'duplicates_error',
          'data_import_format_csv',
          'data_import_format_xlsx',
          'data_import_format_ofx',
          'data_import_format_pdf',
          'data_import_ai_categorize_title',
          'tools_price_watch',
          'price_watch_savings_heading',
          'price_watch_stores_title',
          'price_watch_cheapest_badge',
        ];

        final english = AppLocalizations(const Locale('en'));
        final localizedLocales = AppLocalizations.supportedLocales.where(
          (locale) => locale.languageCode != 'en',
        );
        for (final locale in localizedLocales) {
          final localizations = AppLocalizations(locale);
          for (final key in keys) {
            expect(
              localizations.tr(key),
              isNot(english.tr(key)),
              reason:
                  '${locale.languageCode} should not fall back to English '
                  'for $key.',
            );
          }
        }
      },
    );

    test(
      'review labels do not reuse legacy Italian placeholders in other locales',
      () {
        const placeholders = {
          'transaction_items_heading': 'Elementi',
          'receipts_filter_needs_review': 'Necessita di revisione',
        };
        for (final locale in AppLocalizations.supportedLocales.where(
          (locale) => locale.languageCode != 'it',
        )) {
          for (final entry in placeholders.entries) {
            expect(
              AppLocalizations(locale).tr(entry.key),
              isNot(entry.value),
              reason:
                  '${locale.languageCode}/${entry.key} must use its own language',
            );
          }
        }
      },
    );

    test('lookup resolves service keys for every supported locale', () {
      const keys = <String>[
        'bill_due_soon',
        'bill_due_today',
        'error_session_expired',
        'error_network_offline',
        'error_timeout',
        'error_forbidden',
        'error_not_found',
        'error_invalid_categories',
        'error_purchase_syncing',
        'error_purchase_canceled',
        'error_purchase_in_progress',
        'error_receipt_extraction_failed',
      ];

      for (final locale in AppLocalizations.supportedLocales) {
        for (final key in keys) {
          expect(
            AppLocalizations.lookup(key, languageCode: locale.languageCode),
            isNot(key),
            reason:
                '${locale.languageCode} should provide a service translation '
                'for $key.',
          );
        }
      }
    });
  });
}
