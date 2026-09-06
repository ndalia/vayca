import { Image } from 'expo-image';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import type { PublicTrip, TripDraft } from '@vayca/domain';
import { formatDateRange, dayCount } from '../lib/format';

export function TripDossier({
  trip,
  author,
  onPress,
  onSave,
  saved = false,
}: {
  trip: TripDraft | PublicTrip;
  author?: string;
  onPress?: () => void;
  onSave?: () => void;
  saved?: boolean;
}) {
  const days = trip.days ?? [];
  const tags = trip.tags ?? [];
  const placeCount = days.reduce((count, day) => count + (day.stops ?? []).length, 0);
  return (
    <View style={styles.wrap}>
      <Pressable
        onPress={onPress}
        style={styles.main}
        accessibilityRole="button"
        accessibilityLabel={`Open ${trip.title}`}
      >
        {trip.coverMediaUrl ? (
          <Image
            source={{ uri: trip.coverMediaUrl }}
            style={styles.image}
            contentFit="cover"
            transition={200}
          />
        ) : (
          <View style={styles.imagePlaceholder}>
            <Text style={styles.imageMark}>✦</Text>
          </View>
        )}
        <View style={styles.info}>
          <Text style={styles.kicker}>
            {trip.city} · {dayCount(trip.startDate, trip.endDate)} days
          </Text>
          <Text style={styles.title}>{trip.title}</Text>
          <Text style={styles.meta}>
            {author ? `By ${author} · ` : ''}
            {formatDateRange(trip.startDate, trip.endDate)} · {placeCount} places
          </Text>
          <View style={styles.tags}>
            {tags
              .filter((tag) => tag !== 'draft')
              .slice(0, 3)
              .map((tag) => (
                <Text key={tag} style={styles.tag}>
                  {tag}
                </Text>
              ))}
          </View>
        </View>
      </Pressable>
      {onSave ? (
        <Pressable
          onPress={onSave}
          style={styles.save}
          accessibilityRole="button"
          accessibilityLabel={saved ? 'Remove saved trip' : 'Save trip'}
        >
          <Text style={styles.saveText}>{saved ? 'Saved' : 'Save'}</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: {
    backgroundColor: '#FCFAF3',
    borderWidth: 1,
    borderColor: '#D9DED5',
    borderRadius: 16,
    overflow: 'hidden',
    position: 'relative',
  },
  main: { flexDirection: 'column', gap: 0 },
  image: { width: '100%', height: 168, backgroundColor: '#D9DED5' },
  imagePlaceholder: {
    width: '100%',
    height: 168,
    backgroundColor: '#E0E8DE',
    alignItems: 'center',
    justifyContent: 'center',
  },
  imageMark: { color: '#B7654D', fontSize: 38 },
  info: { padding: 16 },
  kicker: {
    color: '#6F766D',
    fontSize: 11,
    letterSpacing: 0.5,
    textTransform: 'uppercase',
    marginBottom: 7,
  },
  title: {
    color: '#243129',
    fontFamily: 'Georgia',
    fontSize: 23,
    lineHeight: 26,
    paddingRight: 34,
  },
  meta: { color: '#6F766D', fontSize: 12, lineHeight: 17, marginTop: 9 },
  tags: { flexDirection: 'row', gap: 8, marginTop: 8, flexWrap: 'wrap' },
  tag: {
    color: '#243129',
    fontSize: 11,
    borderBottomWidth: 1,
    borderBottomColor: '#D6A38B',
    paddingBottom: 2,
  },
  save: {
    position: 'absolute',
    right: 0,
    top: 12,
    minHeight: 34,
    justifyContent: 'center',
    paddingHorizontal: 11,
    borderRadius: 18,
    backgroundColor: 'rgba(252,250,243,0.92)',
    borderWidth: 1,
    borderColor: '#D9DED5',
  },
  saveText: { color: '#243129', fontSize: 11, fontWeight: '700' },
});
