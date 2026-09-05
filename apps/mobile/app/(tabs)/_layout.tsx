import { Tabs } from 'expo-router';
import type { BottomTabBarProps } from '@react-navigation/bottom-tabs';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

function EditorialTabBar({ state, descriptors, navigation }: BottomTabBarProps) {
  const insets = useSafeAreaInsets();
  return (
    <View style={[styles.bar, { paddingBottom: Math.max(insets.bottom, 10) }]}>
      {state.routes.map((route, index) => {
        const focused = state.index === index;
        const label = descriptors[route.key]?.options.title ?? route.name;
        return (
          <Pressable
            key={route.key}
            accessibilityRole="tab"
            accessibilityState={{ selected: focused }}
            accessibilityLabel={String(label)}
            onPress={() => navigation.navigate(route.name)}
            style={styles.item}
          >
            <View style={[styles.activeRule, focused && styles.activeRuleOn]} />
            <Text style={[styles.number, focused && styles.activeText]}>
              {String(index + 1).padStart(2, '0')}
            </Text>
            <Text style={[styles.label, focused && styles.activeText]}>{label}</Text>
          </Pressable>
        );
      })}
    </View>
  );
}

export default function TabsLayout() {
  return (
    <Tabs tabBar={(props) => <EditorialTabBar {...props} />} screenOptions={{ headerShown: false }}>
      <Tabs.Screen name="index" options={{ title: 'Home' }} />
      <Tabs.Screen name="discover" options={{ title: 'Discover' }} />
      <Tabs.Screen name="trips" options={{ title: 'Trips' }} />
      <Tabs.Screen name="you" options={{ title: 'You' }} />
    </Tabs>
  );
}

const styles = StyleSheet.create({
  bar: {
    flexDirection: 'row',
    borderTopWidth: 1,
    borderTopColor: '#D9DED5',
    backgroundColor: '#F3EFE5',
    paddingTop: 8,
  },
  item: {
    flex: 1,
    minHeight: 54,
    alignItems: 'center',
    justifyContent: 'center',
    gap: 3,
    position: 'relative',
  },
  activeRule: {
    position: 'absolute',
    top: -9,
    width: 28,
    height: 2,
    backgroundColor: 'transparent',
  },
  activeRuleOn: { backgroundColor: '#B7654D' },
  number: { color: '#9EA69C', fontSize: 9, letterSpacing: 1 },
  label: { color: '#6F766D', fontSize: 12, fontWeight: '600' },
  activeText: { color: '#243129' },
});
