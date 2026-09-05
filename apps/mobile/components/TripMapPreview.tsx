import { useMemo, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import type { TripMapPoint } from '@vayca/domain';

export function TripMapPreview({
  points,
  compact = false,
}: {
  points?: TripMapPoint[];
  compact?: boolean;
}) {
  const [size, setSize] = useState({ width: 0, height: 0 });
  const route = useMemo(() => {
    const source = points ?? [];
    const stride = Math.max(1, Math.ceil(source.length / 18));
    const usable = source.filter((_, index) => index % stride === 0).slice(0, 18);
    if (!usable.length) return { points: [], segments: [] };
    const minLatitude = Math.min(...usable.map((point) => point.latitude));
    const maxLatitude = Math.max(...usable.map((point) => point.latitude));
    const minLongitude = Math.min(...usable.map((point) => point.longitude));
    const maxLongitude = Math.max(...usable.map((point) => point.longitude));
    const latitudeRange = Math.max(maxLatitude - minLatitude, 0.0001);
    const longitudeRange = Math.max(maxLongitude - minLongitude, 0.0001);
    const inset = 12;
    const mapped = usable.map((point) => ({
      ...point,
      x:
        inset +
        ((point.longitude - minLongitude) / longitudeRange) * Math.max(size.width - inset * 2, 1),
      y:
        inset +
        ((maxLatitude - point.latitude) / latitudeRange) * Math.max(size.height - inset * 2, 1),
    }));
    const segments = mapped.slice(1).map((point, index) => {
      const previous = mapped[index]!;
      const dx = point.x - previous.x;
      const dy = point.y - previous.y;
      const length = Math.sqrt(dx * dx + dy * dy);
      return {
        left: (point.x + previous.x) / 2 - length / 2,
        top: (point.y + previous.y) / 2 - 1,
        width: length,
        angle: `${(Math.atan2(dy, dx) * 180) / Math.PI}deg`,
      };
    });
    return { points: mapped, segments };
  }, [points, size]);

  return (
    <View
      style={[styles.frame, compact && styles.compact]}
      onLayout={(event) => {
        const { width, height } = event.nativeEvent.layout;
        if (width !== size.width || height !== size.height) setSize({ width, height });
      }}
      accessibilityLabel={route.points.length ? 'GPS trail map' : 'No GPS trail yet'}
    >
      <View style={styles.gridVertical} />
      <View style={styles.gridHorizontal} />
      {route.segments.map((segment, index) => (
        <View
          key={`segment-${index}`}
          style={[
            styles.segment,
            {
              left: segment.left,
              top: segment.top,
              width: segment.width,
              transform: [{ rotate: segment.angle }],
            },
          ]}
        />
      ))}
      {route.points.map((point, index) => (
        <View
          key={point.id}
          style={[
            styles.point,
            index === 0 && styles.startPoint,
            { left: point.x - 4, top: point.y - 4 },
          ]}
        />
      ))}
      <Text style={styles.caption}>
        {route.points.length ? 'GPS trail' : 'Map appears when photos have GPS'}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  frame: {
    height: 150,
    backgroundColor: '#E6EADF',
    borderRadius: 14,
    overflow: 'hidden',
    position: 'relative',
  },
  compact: { height: 104 },
  gridVertical: {
    position: 'absolute',
    left: '33%',
    top: 0,
    bottom: 0,
    width: 1,
    backgroundColor: '#D2D9CE',
  },
  gridHorizontal: {
    position: 'absolute',
    left: 0,
    right: 0,
    top: '48%',
    height: 1,
    backgroundColor: '#D2D9CE',
  },
  segment: {
    height: 2,
    backgroundColor: '#B7654D',
    opacity: 0.7,
    position: 'absolute',
  },
  point: {
    width: 8,
    height: 8,
    borderRadius: 4,
    backgroundColor: '#B7654D',
    borderWidth: 2,
    borderColor: '#F3EFE5',
    position: 'absolute',
  },
  startPoint: { backgroundColor: '#B9825E' },
  caption: {
    position: 'absolute',
    right: 10,
    bottom: 8,
    color: '#6F766D',
    fontSize: 9,
    letterSpacing: 0.8,
    textTransform: 'uppercase',
  },
});
