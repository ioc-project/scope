/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { AnomalyLayer, AnomalyReportItem } from '@/types/scope.type';

export interface ParsedAnomalyReports {
  /** Metrics on which each session is an outlier, by session id. */
  metricsBySession: Map<string, Set<string>>;
  /** The layers besides the metrics (text, graph) in which each session is an outlier. */
  layersBySession: Map<string, Set<AnomalyLayer>>;
  /** How anomalous the sessions are, all the layers together; empty for reports that have none. */
  fusedScores: Map<string, number>;
}

const add = <T>(map: Map<string, Set<T>>, sessionId: string, value: T) => {
  if (!map.has(sessionId)) {
    map.set(sessionId, new Set());
  }
  map.get(sessionId)?.add(value);
};

/**
 * What the anomaly reports of a semantic group say about its sessions. A report is
 * about a metric (`metadata.metric`) or about a layer (`metadata.layer`: text, graph);
 * the reports of an older detection have no layer, and the ones of the text and graph
 * layers are only about the sessions they flag, so nothing is read from a report that
 * can't be parsed or is about neither.
 */
export const parseAnomalyReports = (
  reports: AnomalyReportItem[]
): ParsedAnomalyReports => {
  const parsed: ParsedAnomalyReports = {
    metricsBySession: new Map(),
    layersBySession: new Map(),
    fusedScores: new Map()
  };

  for (const report of reports) {
    try {
      const metadata = JSON.parse(report.metadata) as {
        metric?: string;
        layer?: string;
        fused_scores?: Record<string, number>;
      };
      for (const [sessionId, score] of Object.entries(
        metadata.fused_scores ?? {}
      )) {
        parsed.fusedScores.set(sessionId, score);
      }
      if (metadata.layer === 'text' || metadata.layer === 'graph') {
        for (const sessionId of report.outliers_values) {
          add(parsed.layersBySession, sessionId, metadata.layer);
        }
      } else if (metadata.metric) {
        for (const sessionId of report.outliers_values) {
          add(parsed.metricsBySession, sessionId, metadata.metric);
        }
      }
    } catch {
      continue;
    }
  }
  return parsed;
};
