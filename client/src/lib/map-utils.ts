// This file contains utility functions for working with maps

// Calculate distance between two coordinates in kilometers using Haversine formula
export function calculateDistance(
  lat1: number, 
  lon1: number, 
  lat2: number, 
  lon2: number
): number {
  const R = 6371; // Radius of the Earth in km
  const dLat = deg2rad(lat2 - lat1);
  const dLon = deg2rad(lon2 - lon1);
  const a = 
    Math.sin(dLat/2) * Math.sin(dLat/2) +
    Math.cos(deg2rad(lat1)) * Math.cos(deg2rad(lat2)) * 
    Math.sin(dLon/2) * Math.sin(dLon/2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1-a));
  const d = R * c; // Distance in km
  return d;
}

function deg2rad(deg: number): number {
  return deg * (Math.PI/180);
}

// Convert an address to coordinates (placeholder for geocoding functionality)
export function geocodeAddress(address: string): Promise<{ lat: number; lng: number }> {
  // In a real app, this would call a geocoding service like Google Maps or Mapbox
  // For demo purposes, we'll return some hardcoded coordinates
  return new Promise((resolve) => {
    setTimeout(() => {
      // Return some default coordinates (Paris)
      resolve({ lat: 48.8566, lng: 2.3522 });
    }, 500);
  });
}

// Popular travel destinations with coordinates
export const popularDestinations = [
  { id: 1, name: "Paris", country: "France", lat: 48.8566, lng: 2.3522 },
  { id: 2, name: "Venice", country: "Italy", lat: 45.4408, lng: 12.3155 },
  { id: 3, name: "Kyoto", country: "Japan", lat: 35.0116, lng: 135.7681 },
  { id: 4, name: "New York", country: "USA", lat: 40.7128, lng: -74.0060 },
  { id: 5, name: "Santorini", country: "Greece", lat: 36.3932, lng: 25.4615 },
  { id: 6, name: "Barcelona", country: "Spain", lat: 41.3851, lng: 2.1734 },
  { id: 7, name: "Cape Town", country: "South Africa", lat: -33.9249, lng: 18.4241 },
  { id: 8, name: "Sydney", country: "Australia", lat: -33.8688, lng: 151.2093 }
];

// Travel categories/preferences
export const travelCategories = [
  { id: "beaches", name: "Beaches", imageUrl: "https://images.unsplash.com/photo-1520250497591-112f2f40a3f4?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80" },
  { id: "adventure", name: "Adventure", imageUrl: "https://images.unsplash.com/photo-1533227268428-f9ed0900fb3b?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80" },
  { id: "culinary", name: "Culinary", imageUrl: "https://images.unsplash.com/photo-1504567961542-e24d9439a724?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80" },
  { id: "cultural", name: "Cultural", imageUrl: "https://images.unsplash.com/photo-1520250497591-112f2f40a3f4?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80" },
  { id: "hiking", name: "Hiking", imageUrl: "https://images.unsplash.com/photo-1566073771259-6a8506099945?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80" },
  { id: "wellness", name: "Wellness", imageUrl: "https://images.unsplash.com/photo-1580137189272-c9379f8864fd?ixlib=rb-1.2.1&auto=format&fit=crop&w=500&q=80" }
];

// Sample itinerary data
export const sampleItineraries = [
  {
    id: 1,
    title: "Swiss Alps Adventure",
    destination: "Swiss Alps",
    duration: "7 days",
    description: "Experience the breathtaking beauty of the Swiss Alps with this 7-day itinerary covering Lucerne, Interlaken, and Zermatt.",
    coverImage: "https://images.unsplash.com/photo-1476514525535-07fb3b4ae5f1?ixlib=rb-1.2.1&auto=format&fit=crop&w=800&q=80",
    user: {
      id: 1,
      name: "Emma Wilson",
      profileImage: "https://images.unsplash.com/photo-1494790108377-be9c29b29330?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
    },
    rating: 4.9,
    category: "Mountain Getaway",
    categoryColor: "green",
    createdAt: "3 days ago",
    viewCount: 1200
  },
  {
    id: 2,
    title: "Thailand Island Hopping",
    destination: "Thailand",
    duration: "10 days",
    description: "Discover the pristine beaches and crystal clear waters of Thailand's best islands with this 10-day ultimate relaxation journey.",
    coverImage: "https://images.unsplash.com/photo-1454391304352-2bf4678b1a7a?ixlib=rb-1.2.1&auto=format&fit=crop&w=800&q=80",
    user: {
      id: 2,
      name: "Michael Chen",
      profileImage: "https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
    },
    rating: 4.7,
    category: "Beach Escape",
    categoryColor: "blue",
    createdAt: "1 week ago",
    viewCount: 3400
  },
  {
    id: 3,
    title: "Japan: City & Culture",
    destination: "Japan",
    duration: "14 days",
    description: "Immerse yourself in Japanese culture with this 14-day journey through Tokyo, Kyoto, Osaka, and the peaceful countryside.",
    coverImage: "https://images.unsplash.com/photo-1473186578172-c141e6798cf4?ixlib=rb-1.2.1&auto=format&fit=crop&w=800&q=80",
    user: {
      id: 3,
      name: "Sofia Garcia",
      profileImage: "https://images.unsplash.com/photo-1438761681033-6461ffad8d80?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
    },
    rating: 4.8,
    category: "Urban Exploration",
    categoryColor: "pink",
    createdAt: "2 weeks ago",
    viewCount: 5700
  }
];

// Community members
export const communityMembers = [
  {
    id: 1,
    name: "David Rodriguez",
    location: "Barcelona, Spain",
    tripsCount: 27,
    profileImage: "https://images.unsplash.com/photo-1531427186611-ecfd6d936c79?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80",
    topDestinations: ["Greece", "Thailand", "Portugal"]
  },
  {
    id: 2,
    name: "Emma Wilson",
    location: "Zurich, Switzerland",
    tripsCount: 42,
    profileImage: "https://images.unsplash.com/photo-1494790108377-be9c29b29330?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80",
    topDestinations: ["Switzerland", "Austria", "Italy"]
  },
  {
    id: 3,
    name: "Michael Chen",
    location: "Tokyo, Japan",
    tripsCount: 36,
    profileImage: "https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80",
    topDestinations: ["Japan", "Thailand", "Vietnam"]
  }
];
