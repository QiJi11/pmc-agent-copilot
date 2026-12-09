import React, { useEffect, useRef } from 'react';
import * as echarts from 'echarts';

export default function EChartBox({ option, height = 260, onChartClick }) {
  const hostRef = useRef(null);
  const instanceRef = useRef(null);

  useEffect(() => {
    const dom = hostRef.current;
    if (!dom) return undefined;
    const chart = echarts.init(dom);
    instanceRef.current = chart;

    if (onChartClick) {
      chart.on('click', onChartClick);
    }

    const observer = new ResizeObserver(() => {
      chart.resize();
    });
    observer.observe(dom);

    return () => {
      observer.disconnect();
      chart.dispose();
      instanceRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (instanceRef.current && option) {
      instanceRef.current.setOption(option, { notMerge: true });
    }
  }, [option]);

  return <div ref={hostRef} style={{ width: '100%', height: `${height}px` }} />;
}
