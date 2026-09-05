import type { ReactNode } from 'react';
import {
  ScrollView,
  StyleSheet,
  Text as RNText,
  View,
  type ScrollViewProps,
  type ViewStyle,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

export function Screen({
  children,
  contentStyle,
  ...props
}: ScrollViewProps & { contentStyle?: ViewStyle }) {
  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <ScrollView
        {...props}
        style={styles.scroll}
        contentContainerStyle={[styles.content, contentStyle]}
        showsVerticalScrollIndicator={false}
      >
        {children}
      </ScrollView>
    </SafeAreaView>
  );
}

export function SectionHeading({
  eyebrow,
  title,
  action,
}: {
  eyebrow?: string;
  title: string;
  action?: ReactNode;
}) {
  return (
    <View style={styles.headingRow}>
      <View style={{ flex: 1 }}>
        {eyebrow ? (
          <View>
            <TextLabel>{eyebrow}</TextLabel>
          </View>
        ) : null}
        <TextHeading>{title}</TextHeading>
      </View>
      {action}
    </View>
  );
}

export function TextLabel({ children }: { children: ReactNode }) {
  return <Text style={styles.label}>{children}</Text>;
}

export function TextHeading({ children, large = false }: { children: ReactNode; large?: boolean }) {
  return <Text style={[styles.heading, large && styles.headingLarge]}>{children}</Text>;
}

export function Text({ children, style }: { children: ReactNode; style?: object }) {
  return <RNText style={[styles.body, style]}>{children}</RNText>;
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: '#F3EFE5' },
  scroll: { flex: 1 },
  content: { paddingHorizontal: 20, paddingBottom: 40, gap: 28 },
  headingRow: { flexDirection: 'row', alignItems: 'flex-end', gap: 12 },
  label: {
    color: '#6F766D',
    fontSize: 11,
    letterSpacing: 1.4,
    textTransform: 'uppercase',
    marginBottom: 8,
  },
  heading: { color: '#243129', fontSize: 24, lineHeight: 29, fontFamily: 'Georgia' },
  headingLarge: { fontSize: 46, lineHeight: 48 },
  body: { color: '#243129', fontSize: 15, lineHeight: 22 },
});
