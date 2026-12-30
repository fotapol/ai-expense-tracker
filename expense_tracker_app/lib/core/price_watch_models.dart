enum PriceWatchSortBy {
  purchasesDesc('purchases_desc', 'price_watch_sort_purchases'),
  savingsDesc('savings_desc', 'price_watch_sort_savings'),
  priceChangeDesc('price_change_desc', 'price_watch_sort_price_up'),
  priceChangeAsc('price_change_asc', 'price_watch_sort_price_down'),
  latestPriceDesc('latest_price_desc', 'price_watch_sort_latest_price'),
  nameAsc('name_asc', 'price_watch_sort_name');

  const PriceWatchSortBy(this.apiValue, this.labelKey);

  final String apiValue;
  final String labelKey;
}

double _parseDouble(Object? value, {double fallback = 0.0}) {
  if (value == null) return fallback;
  if (value is num) return value.toDouble();
  return double.tryParse(value.toString()) ?? fallback;
}

double? _parseNullableDouble(Object? value) {
  if (value == null) return null;
  if (value is num) return value.toDouble();
  return double.tryParse(value.toString());
}

int _parseInt(Object? value, {int fallback = 0}) {
  if (value == null) return fallback;
  if (value is num) return value.toInt();
  return int.tryParse(value.toString()) ?? fallback;
}

DateTime _parseDateTime(Object? value) {
  if (value is DateTime) return value.toLocal();
  if (value != null) {
    final parsed = DateTime.tryParse(value.toString());
    if (parsed != null) return parsed.toLocal();
  }
  return DateTime.now();
}

String? _parseNullableString(Object? value) {
  final text = value?.toString().trim();
  if (text == null || text.isEmpty) return null;
  return text;
}

class PriceWatchSummaryMetrics {
  const PriceWatchSummaryMetrics({
    required this.currency,
    required this.totalSavings,
    required this.totalSpentOnDiscountedItems,
    required this.totalBeforeDiscount,
    required this.effectiveSavingsRatePct,
    required this.discountedItemsCount,
    required this.receiptsWithDiscountsCount,
    required this.trackedItemsCount,
    required this.totalUniqueItemsCount,
    required this.priceIncreasedItemsCount,
    required this.priceDecreasedItemsCount,
    required this.averagePriceChangePct,
  });

  final String currency;
  final double totalSavings;
  final double totalSpentOnDiscountedItems;
  final double totalBeforeDiscount;
  final double? effectiveSavingsRatePct;
  final int discountedItemsCount;
  final int receiptsWithDiscountsCount;
  final int trackedItemsCount;
  final int totalUniqueItemsCount;
  final int priceIncreasedItemsCount;
  final int priceDecreasedItemsCount;
  final double? averagePriceChangePct;

  factory PriceWatchSummaryMetrics.fromJson(Map<String, dynamic> json) {
    return PriceWatchSummaryMetrics(
      currency: (json['currency']?.toString() ?? 'EUR').toUpperCase(),
      totalSavings: _parseDouble(json['total_savings']),
      totalSpentOnDiscountedItems: _parseDouble(
        json['total_spent_on_discounted_items'],
      ),
      totalBeforeDiscount: _parseDouble(json['total_before_discount']),
      effectiveSavingsRatePct: _parseNullableDouble(
        json['effective_savings_rate_pct'],
      ),
      discountedItemsCount: _parseInt(json['discounted_items_count']),
      receiptsWithDiscountsCount: _parseInt(
        json['receipts_with_discounts_count'],
      ),
      trackedItemsCount: _parseInt(json['tracked_items_count']),
      totalUniqueItemsCount: _parseInt(json['total_unique_items_count']),
      priceIncreasedItemsCount: _parseInt(json['price_increased_items_count']),
      priceDecreasedItemsCount: _parseInt(json['price_decreased_items_count']),
      averagePriceChangePct: _parseNullableDouble(
        json['average_price_change_pct'],
      ),
    );
  }
}

class DiscountMerchantSummary {
  const DiscountMerchantSummary({
    required this.merchantName,
    required this.totalSavings,
    required this.discountedItemsCount,
    required this.receiptsWithDiscountsCount,
    required this.averageDiscountPct,
  });

  final String merchantName;
  final double totalSavings;
  final int discountedItemsCount;
  final int receiptsWithDiscountsCount;
  final double? averageDiscountPct;

  factory DiscountMerchantSummary.fromJson(Map<String, dynamic> json) {
    return DiscountMerchantSummary(
      merchantName: json['merchant_name']?.toString() ?? '',
      totalSavings: _parseDouble(json['total_savings']),
      discountedItemsCount: _parseInt(json['discounted_items_count']),
      receiptsWithDiscountsCount: _parseInt(
        json['receipts_with_discounts_count'],
      ),
      averageDiscountPct: _parseNullableDouble(json['average_discount_pct']),
    );
  }
}

class MerchantPriceComparison {
  const MerchantPriceComparison({
    required this.merchantName,
    required this.purchaseCount,
    required this.latestUnitPrice,
    required this.averageUnitPrice,
    required this.minUnitPrice,
    required this.maxUnitPrice,
    required this.totalSavings,
    required this.lastPurchasedAt,
    required this.isCheapest,
  });

  final String merchantName;
  final int purchaseCount;
  final double latestUnitPrice;
  final double averageUnitPrice;
  final double minUnitPrice;
  final double maxUnitPrice;
  final double totalSavings;
  final DateTime lastPurchasedAt;
  final bool isCheapest;

  factory MerchantPriceComparison.fromJson(Map<String, dynamic> json) {
    return MerchantPriceComparison(
      merchantName: json['merchant_name']?.toString() ?? '',
      purchaseCount: _parseInt(json['purchase_count'], fallback: 1),
      latestUnitPrice: _parseDouble(json['latest_unit_price']),
      averageUnitPrice: _parseDouble(json['average_unit_price']),
      minUnitPrice: _parseDouble(json['min_unit_price']),
      maxUnitPrice: _parseDouble(json['max_unit_price']),
      totalSavings: _parseDouble(json['total_savings']),
      lastPurchasedAt: _parseDateTime(json['last_purchased_at']),
      isCheapest: json['is_cheapest'] == true,
    );
  }
}

class PriceWatchHistoryPoint {
  const PriceWatchHistoryPoint({
    required this.transactionId,
    required this.itemId,
    required this.occurredAt,
    required this.merchantName,
    required this.description,
    required this.qty,
    required this.unit,
    required this.paidUnitPrice,
    required this.regularUnitPrice,
    required this.lineAmount,
    required this.discountAmount,
    required this.originalCurrency,
    required this.originalUnitPrice,
    required this.hasDiscount,
  });

  final String transactionId;
  final String itemId;
  final DateTime occurredAt;
  final String merchantName;
  final String description;
  final double? qty;
  final String? unit;
  final double paidUnitPrice;
  final double? regularUnitPrice;
  final double lineAmount;
  final double discountAmount;
  final String originalCurrency;
  final double originalUnitPrice;
  final bool hasDiscount;

  factory PriceWatchHistoryPoint.fromJson(Map<String, dynamic> json) {
    return PriceWatchHistoryPoint(
      transactionId: json['transaction_id']?.toString() ?? '',
      itemId: json['item_id']?.toString() ?? '',
      occurredAt: _parseDateTime(json['occurred_at']),
      merchantName: json['merchant_name']?.toString() ?? '',
      description: json['description']?.toString() ?? '',
      qty: _parseNullableDouble(json['qty']),
      unit: _parseNullableString(json['unit']),
      paidUnitPrice: _parseDouble(json['paid_unit_price']),
      regularUnitPrice: _parseNullableDouble(json['regular_unit_price']),
      lineAmount: _parseDouble(json['line_amount']),
      discountAmount: _parseDouble(json['discount_amount']),
      originalCurrency: (json['original_currency']?.toString() ?? 'EUR')
          .toUpperCase(),
      originalUnitPrice: _parseDouble(json['original_unit_price']),
      hasDiscount: json['has_discount'] == true,
    );
  }
}

class PriceWatchItemSummary {
  const PriceWatchItemSummary({
    required this.itemKey,
    required this.displayName,
    required this.brandName,
    required this.unit,
    required this.categoryId,
    required this.categoryName,
    required this.categoryCode,
    required this.parentCategoryCode,
    required this.purchaseCount,
    required this.merchantCount,
    required this.latestUnitPrice,
    required this.previousUnitPrice,
    required this.firstUnitPrice,
    required this.minUnitPrice,
    required this.maxUnitPrice,
    required this.averageUnitPrice,
    required this.priceChangeAmount,
    required this.priceChangePct,
    required this.totalSpent,
    required this.totalSavings,
    required this.discountedPurchaseCount,
    required this.cheapestMerchant,
    required this.cheapestUnitPrice,
    required this.latestMerchant,
    required this.firstPurchasedAt,
    required this.lastPurchasedAt,
    required this.sparklinePrices,
  });

  final String itemKey;
  final String displayName;
  final String? brandName;
  final String? unit;
  final String? categoryId;
  final String? categoryName;
  final String? categoryCode;
  final String? parentCategoryCode;
  final int purchaseCount;
  final int merchantCount;
  final double latestUnitPrice;
  final double? previousUnitPrice;
  final double firstUnitPrice;
  final double minUnitPrice;
  final double maxUnitPrice;
  final double averageUnitPrice;
  final double? priceChangeAmount;
  final double? priceChangePct;
  final double totalSpent;
  final double totalSavings;
  final int discountedPurchaseCount;
  final String? cheapestMerchant;
  final double? cheapestUnitPrice;
  final String? latestMerchant;
  final DateTime firstPurchasedAt;
  final DateTime lastPurchasedAt;
  final List<double> sparklinePrices;

  bool get hasPriceIncrease => (priceChangePct ?? 0) > 0;
  bool get hasPriceDrop => (priceChangePct ?? 0) < 0;

  factory PriceWatchItemSummary.fromJson(Map<String, dynamic> json) {
    final rawSparkline =
        json['sparkline_prices'] as List<dynamic>? ?? const <dynamic>[];
    return PriceWatchItemSummary(
      itemKey: json['item_key']?.toString() ?? '',
      displayName: json['display_name']?.toString() ?? '',
      brandName: _parseNullableString(json['brand_name']),
      unit: _parseNullableString(json['unit']),
      categoryId: _parseNullableString(json['category_id']),
      categoryName: _parseNullableString(json['category_name']),
      categoryCode: _parseNullableString(json['category_code']),
      parentCategoryCode: _parseNullableString(json['parent_category_code']),
      purchaseCount: _parseInt(json['purchase_count'], fallback: 1),
      merchantCount: _parseInt(json['merchant_count'], fallback: 1),
      latestUnitPrice: _parseDouble(json['latest_unit_price']),
      previousUnitPrice: _parseNullableDouble(json['previous_unit_price']),
      firstUnitPrice: _parseDouble(json['first_unit_price']),
      minUnitPrice: _parseDouble(json['min_unit_price']),
      maxUnitPrice: _parseDouble(json['max_unit_price']),
      averageUnitPrice: _parseDouble(json['average_unit_price']),
      priceChangeAmount: _parseNullableDouble(json['price_change_amount']),
      priceChangePct: _parseNullableDouble(json['price_change_pct']),
      totalSpent: _parseDouble(json['total_spent']),
      totalSavings: _parseDouble(json['total_savings']),
      discountedPurchaseCount: _parseInt(json['discounted_purchase_count']),
      cheapestMerchant: _parseNullableString(json['cheapest_merchant']),
      cheapestUnitPrice: _parseNullableDouble(json['cheapest_unit_price']),
      latestMerchant: _parseNullableString(json['latest_merchant']),
      firstPurchasedAt: _parseDateTime(json['first_purchased_at']),
      lastPurchasedAt: _parseDateTime(json['last_purchased_at']),
      sparklinePrices: rawSparkline
          .map((value) => _parseDouble(value))
          .toList(growable: false),
    );
  }
}

class PriceWatchOverview {
  const PriceWatchOverview({
    required this.currency,
    required this.summary,
    required this.topSavingsMerchants,
    required this.biggestIncreases,
    required this.biggestDrops,
    required this.items,
    required this.totalItems,
    required this.hasMore,
  });

  final String currency;
  final PriceWatchSummaryMetrics summary;
  final List<DiscountMerchantSummary> topSavingsMerchants;
  final List<PriceWatchItemSummary> biggestIncreases;
  final List<PriceWatchItemSummary> biggestDrops;
  final List<PriceWatchItemSummary> items;
  final int totalItems;
  final bool hasMore;

  factory PriceWatchOverview.fromJson(Map<String, dynamic> json) {
    final rawMerchants =
        json['top_savings_merchants'] as List<dynamic>? ?? const <dynamic>[];
    final rawIncreases =
        json['biggest_increases'] as List<dynamic>? ?? const <dynamic>[];
    final rawDrops =
        json['biggest_drops'] as List<dynamic>? ?? const <dynamic>[];
    final rawItems = json['items'] as List<dynamic>? ?? const <dynamic>[];
    return PriceWatchOverview(
      currency: (json['currency']?.toString() ?? 'EUR').toUpperCase(),
      summary: PriceWatchSummaryMetrics.fromJson(
        (json['summary'] as Map<String, dynamic>?) ?? const <String, dynamic>{},
      ),
      topSavingsMerchants: rawMerchants
          .whereType<Map<String, dynamic>>()
          .map(DiscountMerchantSummary.fromJson)
          .toList(growable: false),
      biggestIncreases: rawIncreases
          .whereType<Map<String, dynamic>>()
          .map(PriceWatchItemSummary.fromJson)
          .toList(growable: false),
      biggestDrops: rawDrops
          .whereType<Map<String, dynamic>>()
          .map(PriceWatchItemSummary.fromJson)
          .toList(growable: false),
      items: rawItems
          .whereType<Map<String, dynamic>>()
          .map(PriceWatchItemSummary.fromJson)
          .toList(growable: false),
      totalItems: _parseInt(json['total_items']),
      hasMore: json['has_more'] == true,
    );
  }
}

class PriceWatchItemDetail {
  const PriceWatchItemDetail({
    required this.currency,
    required this.item,
    required this.merchants,
    required this.history,
  });

  final String currency;
  final PriceWatchItemSummary item;
  final List<MerchantPriceComparison> merchants;
  final List<PriceWatchHistoryPoint> history;

  factory PriceWatchItemDetail.fromJson(Map<String, dynamic> json) {
    final rawMerchants =
        json['merchants'] as List<dynamic>? ?? const <dynamic>[];
    final rawHistory = json['history'] as List<dynamic>? ?? const <dynamic>[];
    return PriceWatchItemDetail(
      currency: (json['currency']?.toString() ?? 'EUR').toUpperCase(),
      item: PriceWatchItemSummary.fromJson(
        (json['item'] as Map<String, dynamic>?) ?? const <String, dynamic>{},
      ),
      merchants: rawMerchants
          .whereType<Map<String, dynamic>>()
          .map(MerchantPriceComparison.fromJson)
          .toList(growable: false),
      history: rawHistory
          .whereType<Map<String, dynamic>>()
          .map(PriceWatchHistoryPoint.fromJson)
          .toList(growable: false),
    );
  }
}

String formatSignedPercentage(double value) {
  final rounded = (value * 10).round() / 10;
  final formatted = rounded == rounded.roundToDouble()
      ? rounded.abs().toStringAsFixed(0)
      : rounded.abs().toStringAsFixed(1);
  if (rounded > 0) return '+$formatted%';
  if (rounded < 0) return '-$formatted%';
  return '0%';
}
