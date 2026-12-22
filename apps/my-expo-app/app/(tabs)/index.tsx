import { Image, StyleSheet, View } from 'react-native';
import { SignedIn, SignedOut, useUser } from '@clerk/clerk-expo';
import { Link } from 'expo-router';

import { HelloWave } from '@/components/HelloWave';
import ParallaxScrollView from '@/components/ParallaxScrollView';
import { ThemedText, ThemedView, ThemedButton } from '@portfolio/ui';
import { SignOutButton } from '@/components/SignOutButton';

export default function HomeScreen() {
  const { user } = useUser();

  return (
    <View style={{ flex: 1 }}>
      <SignedIn>
        <ParallaxScrollView
          headerBackgroundColor={{ light: '#A1CEDC', dark: '#1D3D47' }}
          headerImage={
            <Image
              source={require('@/assets/images/partial-react-logo.png')}
              style={styles.reactLogo}
            />
          }>
          <ThemedView style={styles.titleContainer}>
            <ThemedText type="title">
              Welcome {user?.emailAddresses[0]?.emailAddress ?? 'User'}!
            </ThemedText>
            <HelloWave />
          </ThemedView>
          <View style={styles.signOutContainer}>
            <SignOutButton />
          </View>
        </ParallaxScrollView>
      </SignedIn>
      <SignedOut>
        <View style={styles.signedOutContainer}>
          <ThemedText type="title">Welcome!</ThemedText>
          <ThemedText style={{ marginBottom: 20 }}>Please sign in or sign up to continue.</ThemedText>
          <Link href="/(auth)/sign-in" asChild>
            <ThemedButton title="Sign in" type="primary" />
          </Link>
          <Link href="/(auth)/sign-up" asChild>
            <ThemedButton title="Sign up" type="primary" />
          </Link>
        </View>
      </SignedOut>
    </View>
  );
}

const styles = StyleSheet.create({
  titleContainer: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  reactLogo: {
    height: 178,
    width: 290,
    bottom: 0,
    left: 0,
    position: 'absolute',
  },
  signOutContainer: {
    padding: 10,
    alignItems: 'flex-start',
  },
  signedOutContainer: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    padding: 20,
    backgroundColor: 'black',
  },
});
