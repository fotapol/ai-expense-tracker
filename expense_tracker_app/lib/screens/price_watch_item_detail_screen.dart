import 'dart:math' as math;

import 'package:fl_chart/fl_chart.dart';
import 'package:flutter/material.dart';

import '../core/analytics_filters.dart';
import '../core/api_client.dart';
import '../core/launch_error_copy.dart';
import '../core/localized_dates.dart';
import '../core/money_formatter.dart';
import '../core/money_format_preferences.dart';
import '../core/price_watch_models.dart';
import '../core/redesign_system.dart';
import '../core/session_invalidation.dart';
import '../core/taxonomy_localization.dart';
import '../l10n/app_localizations.dart';
import '../widgets/analytics_shared.dart';
import 'transaction_edit_screen.dart';

class PriceWatchItemDetailScreen extends StatefulWidget {
  const PriceWatchItemDetailScreen({
    super.key,
    required this.itemKey,
    required this.initialTitle,
    this.filters = const AnalyticsFilters(),
  });

  final String itemKey;
  final String initialTitle;
  final AnalyticsFilters filters;

  @override
  State<PriceWatchItemDetailScreen> createState() =>
      _PriceWatchItemDetailScreenState();
}

class _PriceWatchItemDetailScreenState
    extends State<PriceWatchItemDetailScreen> {
  bool _isLoading = true;
  String? _error;
  PriceWatchItemDetail? _detail;

  @override
  void initState() {
    super.initState();
    _loadDetail();
  }

  Future<void> _loadDetail() async {
    setState(() {
      _isLoading = true;
      _error = null;
    });
    try {
      final range = widget.filters.dateRange;
      final payload = await ApiClient.getPriceWatchItemDetail(
        itemKey: widget.itemKey,
        fromDate: range.start,
        toDate: range.end,
        categoryIds: widget.filters.categoryIds.isNotEmpty
            ? widget.filters.categoryIds
            : null,
        subcategoryIds: widget.filters.subcategoryIds.isNotEmpty
            ? widget.filters.subcategoryIds
            : null,
        labelIds: widget.filters.labelIds.isNotEmpty
            ? widget.filters.labelIds
            : null,
      );
      if (!mounted) return;
      setState(() {
        _detail = PriceWatchItemDetail.fromJson(payload);
        _isLoading = false;
      });
    } catch (error) {
      if (await maybeHandleExpiredSession(error)) return;
      if (!mounted) return;
      setState(() {
        _error = friendlyLaunchErrorMessage(
          error,
          fallback: context.tr('price_watch_detail_load_error'),
        );
        _isLoading = false;
      });
    }
  }

  String _formatAxisAmount(String currency, double value) {
    final normalizedCurrency = currency.trim().toUpperCase();
    final symbol = CurrencyDisplay.symbolForCode(normalizedCurrency);
    final usesCurrencyCode = symbol == normalizedCurrency;
    final formattedValue = value >= 1000
        ? '${(value / 1000).toStringAsFixed(value >= 10000 ? 0 : 1)}k'
        : value >= 100
        ? value.toStringAsFixed(0)
        : value.toStringAsFixed(value == value.roundToDouble() ? 0 : 2);

    if (moneyFormatSettings.symbolPosition == 'after') {
      final suffix = usesCurrencyCode ? normalizedCurrency : symbol;
      return '$formattedValue $suffix';
    }
    if (usesCurrencyCode) {
      return '$normalizedCurrency $formattedValue';
    }
    return '$symbol$formattedValue';
  }

  String _formatUnitPrice(String currency, double price, String? unit) {
    final formatted = formatMoney(currency, price);
    if (unit == null || unit.isEmpty) return formatted;
    return '$formatted / $unit';
  }

  Widget _buildChangeBadge(BuildContext context, double pct) {
    final isUp = pct > 0;
    final isDown = pct < 0;
    final color = isUp
        ? ShellStyles.error(context)
        : isDown
        ? ShellStyles.success(context)
        : ShellStyles.textMuted(context);
    final icon = isUp
        ? AppIcons.trendingUp
        : isDown
        ? AppIcons.trendingDown
        : AppIcons.arrowRightLeft;

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.14),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: color.withValues(alpha: 0.35)),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 14, color: color),
          const SizedBox(width: 4),
          Text(
            formatSignedPercentage(pct),
            style: TextStyle(
              color: color,
              fontSize: 12,
              fontWeight: FontWeight.w800,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildHeaderCard(BuildContext context, PriceWatchItemDetail detail) {
    final item = detail.item;
    final currency = detail.currency;
    final categoryLabel = item.categoryCode != null || item.categoryName != null
        ? localizeCategoryByCode(
            context,
            code: item.categoryCode,
            fallbackName: item.categoryName,
          )
        : null;
    final categoryTone = categoryLabel != null
        ? ShellStyles.categoryTone(
            context,
            code: item.categoryCode,
            parentCode: item.parentCategoryCode,
            name: categoryLabel,
          )
        : null;

    final stats = <(String, String, Color?)>[
      (
        context.tr('price_watch_stat_min'),
        formatMoney(currency, item.minUnitPrice),
        ShellStyles.success(context),
      ),
      (
        context.tr('price_watch_stat_avg'),
        formatMoney(currency, item.averageUnitPrice),
        null,
      ),
      (
        context.tr('price_watch_stat_max'),
        formatMoney(currency, item.maxUnitPrice),
        null,
      ),
      (
        context.tr('price_watch_stat_saved'),
        formatMoney(currency, item.totalSavings),
        item.totalSavings > 0 ? ShellStyles.success(context) : null,
      ),
    ];

    return AnalyticsSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              if (categoryLabel != null && categoryTone != null)
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 5,
                  ),
                  decoration: BoxDecoration(
                    color: categoryTone.container,
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: categoryTone.border),
                  ),
                  child: Text(
                    categoryLabel,
                    style: TextStyle(
                      color: categoryTone.foreground,
                      fontSize: 12,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
              if (item.brandName != null)
                Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 5,
                  ),
                  decoration: BoxDecoration(
                    color: ShellStyles.surfaceAlt(context),
                    borderRadius: BorderRadius.circular(12),
                    border: Border.all(color: ShellStyles.border(context)),
                  ),
                  child: Text(
                    item.brandName!,
                    style: TextStyle(
                      color: ShellStyles.textSecondary(context),
                      fontSize: 12,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 12),
          Text(
            item.displayName,
            style: TextStyle(
              color: ShellStyles.textPrimary(context),
              fontSize: 22,
              fontWeight: FontWeight.w800,
              height: 1.2,
            ),
          ),
          const SizedBox(height: 10),
          Wrap(
            spacing: 10,
            runSpacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(
                _formatUnitPrice(currency, item.latestUnitPrice, item.unit),
                style: TextStyle(
                  color: ShellStyles.textPrimary(context),
                  fontSize: 24,
                  fontWeight: FontWeight.w900,
                ),
              ),
              if (item.priceChangePct != null)
                _buildChangeBadge(context, item.priceChangePct!),
            ],
          ),
          const SizedBox(height: 16),
          LayoutBuilder(
            builder: (context, constraints) {
              final columns = constraints.maxWidth >= 420 ? 4 : 2;
              const spacing = 10.0;
              final tileWidth =
                  (constraints.maxWidth - (columns - 1) * spacing) / columns;
              return Wrap(
                spacing: spacing,
                runSpacing: spacing,
                children: [
                  for (final stat in stats)
                    SizedBox(
                      width: tileWidth,
                      child: Container(
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: ShellStyles.surfaceAlt(context),
                          borderRadius: BorderRadius.circular(16),
                          border: Border.all(color: ShellStyles.border(context)),
                        ),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              stat.$1,
                              style: TextStyle(
                                color: ShellStyles.textMuted(context),
                                fontSize: 11,
                                fontWeight: FontWeight.w600,
                              ),
                            ),
                            const SizedBox(height: 4),
                            Text(
                              stat.$2,
                              style: TextStyle(
                                color: stat.$3 ?? ShellStyles.textPrimary(context),
                                fontSize: 14,
                                fontWeight: FontWeight.w800,
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                ],
              );
            },
          ),
        ],
      ),
    );
  }

  LineChartData _buildChartData(
    BuildContext context,
    PriceWatchItemDetail detail,
  ) {
    final history = detail.history;
    final values = history.map((p) => p.paidUnitPrice).toList(growable: false);
    final minVal = values.reduce(math.min);
    final maxVal = values.reduce(math.max);
    final spread = maxVal - minVal;
    final minY = math.max(0.0, minVal - (spread > 0 ? spread * 0.2 : minVal * 0.2));
    final maxY = math.max(
      minY + 1.0,
      maxVal + (spread > 0 ? spread * 0.2 : maxVal * 0.2),
    );
    final interval = math.max((maxY - minY) / 4, 0.25);
    final lineColor = ShellStyles.trendPalette(context).first;
    final discountColor = ShellStyles.success(context);
    final xInterval = math.max(1, (history.length / 4).ceil()).toDouble();

    return LineChartData(
      minY: minY,
      maxY: maxY,
      gridData: FlGridData(
        show: true,
        drawVerticalLine: false,
        horizontalInterval: interval,
        getDrawingHorizontalLine: (_) => FlLine(
          color: ShellStyles.chartGrid(context),
          strokeWidth: 1,
          dashArray: const [4, 4],
        ),
      ),
      borderData: FlBorderData(show: false),
      lineTouchData: LineTouchData(
        handleBuiltInTouches: true,
        touchSpotThreshold: 24,
        getTouchedSpotIndicator: (barData, spotIndexes) => spotIndexes
            .map(
              (index) => TouchedSpotIndicatorData(
                FlLine(
                  color: ShellStyles.chartGrid(context),
                  strokeWidth: 1,
                  dashArray: const [4, 4],
                ),
                FlDotData(
                  show: true,
                  getDotPainter: (spot, percent, bar, dotIndex) =>
                      FlDotCirclePainter(
                        radius: 5,
                        color: history[index].hasDiscount
                            ? discountColor
                            : lineColor,
                        strokeWidth: 2,
                        strokeColor: ShellStyles.surface(context),
                      ),
                ),
              ),
            )
            .toList(),
        touchTooltipData: LineTouchTooltipData(
          fitInsideHorizontally: true,
          fitInsideVertically: true,
          getTooltipColor: (_) => ShellStyles.tooltipSurface(context),
          tooltipPadding: const EdgeInsets.symmetric(
            horizontal: 12,
            vertical: 10,
          ),
          getTooltipItems: (spots) => spots.map((spot) {
            final idx = spot.x.round().clamp(0, history.length - 1);
            final point = history[idx];
            return LineTooltipItem(
              context.tr(
                'price_watch_chart_tooltip',
                params: {
                  'date': formatLocalizedDayMonthYear(context, point.occurredAt),
                  'merchant': point.merchantName,
                  'price': formatMoney(detail.currency, point.paidUnitPrice),
                },
              ),
              TextStyle(
                color: ShellStyles.tooltipText(context),
                fontWeight: FontWeight.w700,
                fontSize: 12,
                height: 1.35,
              ),
            );
          }).toList(),
        ),
      ),
      titlesData: FlTitlesData(
        topTitles: const AxisTitles(sideTitles: SideTitles(showTitles: false)),
        rightTitles: const AxisTitles(
          sideTitles: SideTitles(showTitles: false),
        ),
        leftTitles: AxisTitles(
          sideTitles: SideTitles(
            showTitles: true,
            reservedSize: 46,
            interval: interval,
            getTitlesWidget: (value, meta) => Text(
              _formatAxisAmount(detail.currency, value),
              style: TextStyle(
                color: ShellStyles.textMuted(context),
                fontSize: 11,
              ),
            ),
          ),
        ),
        bottomTitles: AxisTitles(
          sideTitles: SideTitles(
            showTitles: true,
            reservedSize: 30,
            interval: xInterval,
            getTitlesWidget: (value, meta) {
              final idx = value.round();
              if (idx < 0 || idx >= history.length) {
                return const SizedBox.shrink();
              }
              final date = history[idx].occurredAt;
              final label =
                  '${date.day} ${formatLocalizedShortMonth(context, date)}';
              return Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(
                  label,
                  style: TextStyle(
                    color: ShellStyles.textMuted(context),
                    fontSize: 10,
                  ),
                ),
              );
            },
          ),
        ),
      ),
      lineBarsData: [
        LineChartBarData(
          isCurved: true,
          curveSmoothness: 0.22,
          preventCurveOverShooting: true,
          barWidth: 3,
          color: lineColor,
          dotData: FlDotData(
            show: history.length <= 30,
            getDotPainter: (spot, percent, bar, index) => FlDotCirclePainter(
              radius: history[index].hasDiscount ? 4.5 : 3.5,
              color: history[index].hasDiscount ? discountColor : lineColor,
              strokeWidth: 2,
              strokeColor: ShellStyles.surface(context),
            ),
          ),
          belowBarData: BarAreaData(
            show: true,
            color: lineColor.withValues(alpha: 0.08),
          ),
          spots: [
            for (var i = 0; i < history.length; i++)
              FlSpot(i.toDouble(), history[i].paidUnitPrice),
          ],
        ),
      ],
    );
  }

  Widget _buildChartCard(BuildContext context, PriceWatchItemDetail detail) {
    return AnalyticsSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          AnalyticsSectionHeader(
            title: context.tr('price_watch_chart_title'),
            subtitle: context.tr('price_watch_chart_subtitle'),
          ),
          const SizedBox(height: 18),
          SizedBox(
            height: 210,
            child: LineChart(_buildChartData(context, detail)),
          ),
        ],
      ),
    );
  }

  Widget _buildMerchantsCard(
    BuildContext context,
    PriceWatchItemDetail detail,
  ) {
    final currency = detail.currency;
    final successColor = ShellStyles.success(context);

    return AnalyticsSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          AnalyticsSectionHeader(
            title: context.tr('price_watch_stores_title'),
            subtitle: context.tr('price_watch_stores_subtitle'),
          ),
          const SizedBox(height: 14),
          for (var i = 0; i < detail.merchants.length; i++) ...[
            if (i > 0)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 10),
                child: Divider(height: 1, color: ShellStyles.border(context)),
              ),
            _buildMerchantRow(
              context,
              merchant: detail.merchants[i],
              currency: currency,
              successColor: successColor,
              showCheapestBadge:
                  detail.merchants.length > 1 && detail.merchants[i].isCheapest,
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildMerchantRow(
    BuildContext context, {
    required MerchantPriceComparison merchant,
    required String currency,
    required Color successColor,
    required bool showCheapestBadge,
  }) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              child: Wrap(
                spacing: 8,
                runSpacing: 6,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Text(
                    merchant.merchantName,
                    style: TextStyle(
                      color: ShellStyles.textPrimary(context),
                      fontSize: 15,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  if (showCheapestBadge)
                    Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 8,
                        vertical: 3,
                      ),
                      decoration: BoxDecoration(
                        color: successColor.withValues(alpha: 0.14),
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(
                          color: successColor.withValues(alpha: 0.35),
                        ),
                      ),
                      child: Text(
                        context.tr('price_watch_cheapest_badge'),
                        style: TextStyle(
                          color: successColor,
                          fontSize: 11,
                          fontWeight: FontWeight.w800,
                        ),
                      ),
                    ),
                ],
              ),
            ),
            const SizedBox(width: 10),
            Text(
              formatMoney(currency, merchant.averageUnitPrice),
              style: TextStyle(
                color: showCheapestBadge
                    ? successColor
                    : ShellStyles.textPrimary(context),
                fontSize: 15,
                fontWeight: FontWeight.w800,
              ),
            ),
          ],
        ),
        const SizedBox(height: 6),
        Wrap(
          spacing: 12,
          runSpacing: 4,
          children: [
            Text(
              context.tr(
                'price_watch_purchases_count',
                params: {'count': merchant.purchaseCount.toString()},
              ),
              style: TextStyle(
                color: ShellStyles.textMuted(context),
                fontSize: 12,
              ),
            ),
            Text(
              context.tr(
                'price_watch_store_range',
                params: {
                  'min': formatMoney(currency, merchant.minUnitPrice),
                  'max': formatMoney(currency, merchant.maxUnitPrice),
                },
              ),
              style: TextStyle(
                color: ShellStyles.textMuted(context),
                fontSize: 12,
              ),
            ),
            if (merchant.totalSavings > 0)
              Text(
                context.tr(
                  'price_watch_saved_amount',
                  params: {'amount': formatMoney(currency, merchant.totalSavings)},
                ),
                style: TextStyle(
                  color: successColor,
                  fontSize: 12,
                  fontWeight: FontWeight.w700,
                ),
              ),
          ],
        ),
      ],
    );
  }

  Widget _buildHistoryCard(BuildContext context, PriceWatchItemDetail detail) {
    final reversed = detail.history.reversed.toList(growable: false);
    final currency = detail.currency;
    final successColor = ShellStyles.success(context);

    return AnalyticsSurfaceCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          AnalyticsSectionHeader(
            title: context.tr('price_watch_history_title'),
            subtitle: context.tr('price_watch_history_subtitle'),
          ),
          const SizedBox(height: 12),
          for (var i = 0; i < reversed.length; i++) ...[
            if (i > 0) Divider(height: 1, color: ShellStyles.border(context)),
            _buildHistoryRow(
              context,
              point: reversed[i],
              currency: currency,
              successColor: successColor,
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildHistoryRow(
    BuildContext context, {
    required PriceWatchHistoryPoint point,
    required String currency,
    required Color successColor,
  }) {
    final showOriginalCurrency = point.originalCurrency != currency;
    return InkWell(
      borderRadius: BorderRadius.circular(14),
      onTap: () {
        Navigator.push(
          context,
          MaterialPageRoute(
            builder: (_) =>
                TransactionEditScreen(transactionId: point.transactionId),
          ),
        );
      },
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 12),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    point.merchantName,
                    style: TextStyle(
                      color: ShellStyles.textPrimary(context),
                      fontSize: 14,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const SizedBox(height: 3),
                  Text(
                    formatLocalizedDayMonthYear(context, point.occurredAt),
                    style: TextStyle(
                      color: ShellStyles.textMuted(context),
                      fontSize: 12,
                    ),
                  ),
                  if (point.hasDiscount || showOriginalCurrency) ...[
                    const SizedBox(height: 6),
                    Wrap(
                      spacing: 8,
                      runSpacing: 4,
                      children: [
                        if (point.hasDiscount)
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 8,
                              vertical: 3,
                            ),
                            decoration: BoxDecoration(
                              color: successColor.withValues(alpha: 0.14),
                              borderRadius: BorderRadius.circular(8),
                            ),
                            child: Text(
                              context.tr(
                                'price_watch_discount_badge',
                                params: {
                                  'amount': formatMoney(
                                    currency,
                                    point.discountAmount,
                                  ),
                                },
                              ),
                              style: TextStyle(
                                color: successColor,
                                fontSize: 11,
                                fontWeight: FontWeight.w700,
                              ),
                            ),
                          ),
                        if (showOriginalCurrency)
                          Text(
                            context.tr(
                              'price_watch_original_price_note',
                              params: {
                                'price': formatMoney(
                                  point.originalCurrency,
                                  point.originalUnitPrice,
                                ),
                              },
                            ),
                            style: TextStyle(
                              color: ShellStyles.textMuted(context),
                              fontSize: 11,
                            ),
                          ),
                      ],
                    ),
                  ],
                ],
              ),
            ),
            const SizedBox(width: 12),
            Column(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: [
                Text(
                  _formatUnitPrice(currency, point.paidUnitPrice, point.unit),
                  style: TextStyle(
                    color: ShellStyles.textPrimary(context),
                    fontSize: 14,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                if (point.regularUnitPrice != null &&
                    point.regularUnitPrice! > point.paidUnitPrice)
                  Text(
                    formatMoney(currency, point.regularUnitPrice!),
                    style: TextStyle(
                      color: ShellStyles.textMuted(context),
                      fontSize: 12,
                      decoration: TextDecoration.lineThrough,
                    ),
                  ),
              ],
            ),
            const SizedBox(width: 6),
            Padding(
              padding: const EdgeInsets.only(top: 2),
              child: Icon(
                AppIcons.chevronRight,
                size: 16,
                color: ShellStyles.textMuted(context),
              ),
            ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final detail = _detail;
    return Scaffold(
      backgroundColor: ShellStyles.background(context),
      appBar: AppBar(
        title: Text(detail?.item.displayName ?? widget.initialTitle),
        centerTitle: false,
      ),
      body: _isLoading && detail == null
          ? AnalyticsLoadingState(label: context.tr('price_watch_loading'))
          : _error != null && detail == null
          ? AnalyticsErrorState(
              message: _error ?? context.tr('common_error'),
              onRetry: _loadDetail,
            )
          : detail == null
          ? const SizedBox.shrink()
          : RefreshIndicator(
              onRefresh: _loadDetail,
              child: ListView(
                padding: EdgeInsets.fromLTRB(
                  16,
                  12,
                  16,
                  MediaQuery.of(context).padding.bottom + 28,
                ),
                children: [
                  _buildHeaderCard(context, detail),
                  if (detail.history.length >= 2) ...[
                    const SizedBox(height: 16),
                    _buildChartCard(context, detail),
                  ],
                  if (detail.merchants.isNotEmpty) ...[
                    const SizedBox(height: 16),
                    _buildMerchantsCard(context, detail),
                  ],
                  const SizedBox(height: 16),
                  _buildHistoryCard(context, detail),
                ],
              ),
            ),
    );
  }
}
