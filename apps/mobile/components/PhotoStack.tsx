import { Image } from 'expo-image';
import { StyleSheet, Text, View } from 'react-native';
import { imageUrls } from '@vayca/fixtures';

export function PhotoStack({ compact = false }: { compact?: boolean }) {
  const width = compact ? 160 : 205;
  const height = compact ? 180 : 245;
  return (
    <View style={[styles.stack, { width, height }]}>
      <View
        style={[
          styles.photo,
          {
            width: width - 36,
            height: height - 34,
            transform: [{ rotate: '-7deg' }],
            left: 17,
            top: 14,
            backgroundColor: '#E0E8DE',
          },
        ]}
        accessibilityLabel="Barcelona sea trip photo"
      >
        <Image
          source={{ uri: imageUrls.barcelonaSea }}
          style={styles.photoImage}
          contentFit="cover"
        />
        <View style={styles.caption}>
          <Text style={styles.cardLabel}>BARCELONA · GPS</Text>
        </View>
      </View>
      <View
        style={[
          styles.photo,
          {
            width: width - 34,
            height: height - 42,
            transform: [{ rotate: '4deg' }],
            left: 8,
            top: 4,
            backgroundColor: '#E8DED0',
          },
        ]}
        accessibilityLabel="Barcelona street trip photo"
      >
        <Image
          source={{ uri: imageUrls.barcelonaStreet }}
          style={styles.photoImage}
          contentFit="cover"
        />
        <View style={styles.caption}>
          <Text style={styles.cardLabel}>MOMENT · 09:30</Text>
        </View>
      </View>
      <View style={[styles.index, { bottom: compact ? 5 : 10 }]}>
        <View>
          <View style={styles.rule} />
        </View>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  stack: { position: 'relative', alignSelf: 'center' },
  photo: {
    position: 'absolute',
    borderRadius: 16,
    borderWidth: 6,
    borderColor: '#FCFAF3',
    overflow: 'hidden',
  },
  photoImage: { width: '100%', height: '100%' },
  caption: {
    position: 'absolute',
    left: 9,
    right: 9,
    bottom: 9,
    paddingVertical: 7,
    paddingHorizontal: 8,
    borderRadius: 9,
    backgroundColor: 'rgba(252,250,243,0.9)',
  },
  cardLabel: { color: '#243129', fontSize: 9, letterSpacing: 1.1, fontWeight: '700' },
  index: {
    position: 'absolute',
    right: 4,
    left: 4,
    flexDirection: 'row',
    justifyContent: 'flex-end',
  },
  rule: { width: 46, height: 2, backgroundColor: '#B7654D' },
});
