import 'dart:convert';

import 'package:expense_tracker_app/core/price_watch_models.dart';
import 'package:expense_tracker_app/main.dart' show themeProvider;
import 'package:expense_tracker_app/screens/price_watch_item_detail_screen.dart';
import 'package:expense_tracker_app/screens/price_watch_screen.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'adaptive_interface_test.dart' as fixture;
import 'support/authenticated_api.dart';

Map<String, dynamic> _sampleOverviewPayload({bool empty = false}) {
  if (empty) {
    return {
      'currency': 'EUR',
      'summary': {
        'currency': 'EUR',
        'total_savings': '0.00',
        'total_spent_on_discounted_items': '0.00',
        'total_before_discount': '0.00',
        'effective_savings_rate_pct': null,
        'discounted_items_count': 0,
        'receipts_with_discounts_count': 0,
        'tracked_items_count': 0,
        'total_unique_items_count': 0,
        'price_increased_items_count': 0,
        'price_decreased_items_count': 0,
        'average_price_change_pct': null,
      },
      'top_savings_merchants': const [],
      'biggest_increases': const [],
      'biggest_drops': const [],
      'items': const [],
      'total_items': 0,
      'has_more': false,
    };
  }

  final milk = {
    'item_key': 'whole-milk-1l',
    'display_name': 'Whole Milk 1L',
    'brand_name': 'BioFarm',
    'unit': 'l',
    'category_id': 'cat-dairy',
    'category_name': 'Dairy Products',
    'category_code': 'DAIRY_PRODUCTS',
    'parent_category_code': 'FOOD',
    'purchase_count': 3,
    'merchant_count': 2,
    'latest_unit_price': '1.30',
    'previous_unit_price': '1.15',
    'first_unit_price': '1.00',
    'min_unit_price': '1.00',
    'max_unit_price': '1.30',
    'average_unit_price': '1.15',
    'price_change_amount': '0.30',
    'price_change_pct': 30.0,
    'total_spent': '4.45',
    'total_savings': '0.40',
    'discounted_purchase_count': 1,
    'cheapest_merchant': 'Lidl',
    'cheapest_unit_price': '1.00',
    'latest_merchant': 'REWE',
    'first_purchased_at': '2026-03-01T10:00:00Z',
    'last_purchased_at': '2026-05-01T14:00:00Z',
    'sparkline_prices': [1.0, 1.15, 1.3],
  };

  final espresso = {
    'item_key': 'espresso-beans-500g',
    'display_name': 'Espresso Beans 500g',
    'brand_name': 'Lavazza',
    'unit': 'pc',
    'category_id': 'cat-coffee',
    'category_name': 'Coffee and Tea',
    'category_code': 'COFFEE_AND_TEA',
    'parent_category_code': 'FOOD',
    'purchase_count': 2,
    'merchant_count': 1,
    'latest_unit_price': '8.00',
    'previous_unit_price': '10.00',
    'first_unit_price': '10.00',
    'min_unit_price': '8.00',
    'max_unit_price': '10.00',
    'average_unit_price': '9.00',
    'price_change_amount': '-2.00',
    'price_change_pct': -20.0,
    'total_spent': '18.00',
    'total_savings': '2.00',
    'discounted_purchase_count': 1,
    'cheapest_merchant': 'REWE',
    'cheapest_unit_price': '9.00',
    'latest_merchant': 'REWE',
    'first_purchased_at': '2026-04-01T12:00:00Z',
    'last_purchased_at': '2026-05-01T14:00:00Z',
    'sparkline_prices': [10.0, 8.0],
  };

  return {
    'currency': 'EUR',
    'summary': {
      'currency': 'EUR',
      'total_savings': '2.40',
      'total_spent_on_discounted_items': '10.00',
      'total_before_discount': '12.40',
      'effective_savings_rate_pct': 19.4,
      'discounted_items_count': 2,
      'receipts_with_discounts_count': 2,
      'tracked_items_count': 2,
      'total_unique_items_count': 2,
      'price_increased_items_count': 1,
      'price_decreased_items_count': 1,
      'average_price_change_pct': 5.0,
    },
    'top_savings_merchants': [
      {
        'merchant_name': 'REWE',
        'total_savings': '2.00',
        'discounted_items_count': 1,
        'receipts_with_discounts_count': 1,
        'average_discount_pct': 20.0,
      },
      {
        'merchant_name': 'Lidl',
        'total_savings': '0.40',
        'discounted_items_count': 1,
        'receipts_with_discounts_count': 1,
        'average_discount_pct': 16.7,
      },
    ],
    'biggest_increases': [milk],
    'biggest_drops': [espresso],
    'items': [milk, espresso],
    'total_items': 2,
    'has_more': false,
  };
}

Map<String, dynamic> _sampleDetailPayload() {
  final overview = _sampleOverviewPayload();
  return {
    'currency': 'EUR',
    'item': (overview['items'] as List).first,
    'merchants': [
      {
        'merchant_name': 'Lidl',
        'purchase_count': 1,
        'latest_unit_price': '1.00',
        'average_unit_price': '1.00',
        'min_unit_price': '1.00',
        'max_unit_price': '1.00',
        'total_savings': '0.40',
        'last_purchased_at': '2026-03-01T10:00:00Z',
        'is_cheapest': true,
      },
      {
        'merchant_name': 'REWE',
        'purchase_count': 2,
        'latest_unit_price': '1.30',
        'average_unit_price': '1.23',
        'min_unit_price': '1.15',
        'max_unit_price': '1.30',
        'total_savings': '0.00',
        'last_purchased_at': '2026-05-01T14:00:00Z',
        'is_cheapest': false,
      },
    ],
    'history': [
      {
        'transaction_id': 'tx-1',
        'item_id': 'item-1',
        'occurred_at': '2026-03-01T10:00:00Z',
        'merchant_name': 'Lidl',
        'description': 'MILCH 1L',
        'qty': '2.000',
        'unit': 'l',
        'paid_unit_price': '1.00',
        'regular_unit_price': '1.20',
        'line_amount': '2.00',
        'discount_amount': '0.40',
        'original_currency': 'EUR',
        'original_unit_price': '1.00',
        'has_discount': true,
      },
      {
        'transaction_id': 'tx-2',
        'item_id': 'item-2',
        'occurred_at': '2026-05-01T14:00:00Z',
        'merchant_name': 'REWE',
        'description': 'VOLLMILCH 1L',
        'qty': '1.000',
        'unit': 'l',
        'paid_unit_price': '1.30',
        'regular_unit_price': null,
        'line_amount': '1.30',
        'discount_amount': '0.00',
        'original_currency': 'EUR',
        'original_unit_price': '1.30',
        'has_discount': false,
      },
    ],
  };
}

void main() {
  setUp(() async {
    installAuthenticatedApiUser();
    SharedPreferences.setMockInitialValues({});
    await themeProvider.load();
  });

  group('Price Watch models', () {
    test('parses overview and detail JSON including Decimal string fields', () {
      final overview = PriceWatchOverview.fromJson(_sampleOverviewPayload());
      expect(overview.currency, 'EUR');
      expect(overview.summary.totalSavings, 2.4);
      expect(overview.summary.effectiveSavingsRatePct, 19.4);
      expect(overview.items, hasLength(2));
      expect(overview.items.first.hasPriceIncrease, isTrue);
      expect(overview.items.last.hasPriceDrop, isTrue);
      expect(overview.items.first.sparklinePrices, [1.0, 1.15, 1.3]);

      final detail = PriceWatchItemDetail.fromJson(_sampleDetailPayload());
      expect(detail.merchants.first.isCheapest, isTrue);
      expect(detail.history.first.hasDiscount, isTrue);
      expect(detail.history.first.regularUnitPrice, 1.2);
    });

    test('formats signed percentages cleanly', () {
      expect(formatSignedPercentage(12.54), '+12.5%');
      expect(formatSignedPercentage(-20.0), '-20%');
      expect(formatSignedPercentage(0.0), '0%');
    });
  });

  group('PriceWatchScreen & PriceWatchItemDetailScreen', () {
    testWidgets(
      'renders savings hero, movers, filters, and opens item detail screen',
      (tester) async {
        fixture.phone(tester, width: 360);
        final requests = <http.Request>[];

        await http.runWithClient(
          () async {
            await tester.pumpWidget(fixture.app(const PriceWatchScreen()));
            await tester.pumpAndSettle();

            final overviewScroll = find.byType(Scrollable).first;

            expect(find.text('Price Watch'), findsOneWidget);
            expect(find.text('Total discount savings'), findsOneWidget);
            expect(find.text('Top savings by store'), findsOneWidget);

            // Scroll to movers section and switch chip to price drops.
            final dropsChip = find.byKey(
              const ValueKey('price-watch-movers-drops'),
            );
            await tester.scrollUntilVisible(
              dropsChip,
              250,
              scrollable: overviewScroll,
            );
            await tester.pumpAndSettle();
            await tester.tap(dropsChip);
            await tester.pumpAndSettle();
            expect(find.text('Espresso Beans 500g'), findsWidgets);

            // Toggle Repeated (2+) filter chip and verify query parameter.
            final repeatedChip = find.byKey(
              const ValueKey('price-watch-chip-repeated'),
            );
            await tester.scrollUntilVisible(
              repeatedChip,
              250,
              scrollable: overviewScroll,
            );
            await tester.pumpAndSettle();
            await tester.tap(repeatedChip);
            await tester.pumpAndSettle();
            expect(
              requests.last.url.queryParameters['min_purchases'],
              '2',
            );

            // Open item detail screen.
            final itemCard = find.byKey(
              const ValueKey('price-watch-item-whole-milk-1l'),
            );
            await tester.scrollUntilVisible(
              itemCard,
              250,
              scrollable: overviewScroll,
            );
            await tester.pumpAndSettle();
            expect(find.text('Whole Milk 1L'), findsWidgets);
            await tester.tap(itemCard);
            await tester.pumpAndSettle();

            expect(find.byType(PriceWatchItemDetailScreen), findsOneWidget);
            final detailScroll = find.descendant(
              of: find.byType(PriceWatchItemDetailScreen),
              matching: find.byType(Scrollable),
            );
            await tester.scrollUntilVisible(
              find.text('Unit price trend'),
              250,
              scrollable: detailScroll,
            );
            expect(find.text('Unit price trend'), findsOneWidget);

            await tester.scrollUntilVisible(
              find.text('Store comparison'),
              250,
              scrollable: detailScroll,
            );
            expect(find.text('Store comparison'), findsOneWidget);
            expect(find.text('Cheapest'), findsOneWidget);

            await tester.scrollUntilVisible(
              find.text('Purchase history'),
              250,
              scrollable: detailScroll,
            );
            expect(find.text('Purchase history'), findsOneWidget);
            expect(tester.takeException(), isNull);
          },
          () => MockClient((request) async {
            requests.add(request);
            if (request.url.path == '/v1/price-watch/overview') {
              return http.Response(
                jsonEncode(_sampleOverviewPayload()),
                200,
              );
            }
            if (request.url.path == '/v1/price-watch/items/whole-milk-1l') {
              return http.Response(jsonEncode(_sampleDetailPayload()), 200);
            }
            return http.Response('{}', 200);
          }),
        );
      },
    );

    testWidgets('renders empty state cleanly when no items exist', (
      tester,
    ) async {
      fixture.phone(tester, width: 360);

      await http.runWithClient(
        () async {
          await tester.pumpWidget(
            fixture.app(const PriceWatchScreen(), systemText: 1.3),
          );
          await tester.pumpAndSettle();

          expect(find.text('No tracked items yet'), findsOneWidget);
          expect(tester.takeException(), isNull);
        },
        () => MockClient((request) async {
          return http.Response(
            jsonEncode(_sampleOverviewPayload(empty: true)),
            200,
          );
        }),
      );
    });
  });
}
