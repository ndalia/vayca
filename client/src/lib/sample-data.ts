export const sampleUsers = [
  {
    id: 1,
    name: "Sarah Thompson",
    username: "sarahexplores",
    bio: "Adventure seeker | Travel photographer | 20+ countries explored",
    location: "San Francisco, CA",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  },
  {
    id: 2,
    name: "Alex Rivera",
    username: "alexadventures",
    bio: "Travel guide | Foodie | Always looking for the next adventure",
    location: "New York, NY",
    profileImage: "https://images.unsplash.com/photo-1539571696357-5a69c17a67c6?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  },
  {
    id: 3,
    name: "Maya Johnson",
    username: "mayatravels",
    bio: "Digital nomad | Cultural explorer | Sustainable travel advocate",
    location: "Bali, Indonesia",
    profileImage: "https://images.unsplash.com/photo-1524250502761-1ac6f2e30d43?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  },
  {
    id: 4,
    name: "David Chen",
    username: "davidwanders",
    bio: "Backpacker | Photographer | Mountain enthusiast",
    location: "Vancouver, Canada",
    profileImage: "https://images.unsplash.com/photo-1542909168-82c3e7fdca5c?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  }
];

export const sampleItineraries = [
  {
    id: 101,
    user: sampleUsers[0],
    title: "Perfect Weekend in Paris",
    destination: "Paris, France",
    duration: "3 days",
    images: [
      "https://images.unsplash.com/photo-1499856871958-5b9627545d1a?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80",
      "https://images.unsplash.com/photo-1503221043305-f7498f8b7888?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80",
      "https://images.unsplash.com/photo-1502602898657-3e91760cbb34?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80"
    ],
    description: "My curated 3-day itinerary for Paris covering all the must-see spots and hidden gems. Perfect for first-time visitors who want to experience the magic of the City of Light without feeling rushed.",
    likesCount: 248,
    commentsCount: 42,
    createdAt: "2025-04-10T15:30:00Z",
    tags: ["paris", "cityoflight", "weekendtrip", "europe"],
    difficulty: "Easy",
    tripType: "City Break",
    budget: "$$$"
  },
  {
    id: 102,
    user: sampleUsers[1],
    title: "Bali on a Budget: 2-Week Adventure",
    destination: "Bali, Indonesia",
    duration: "14 days",
    images: [
      "https://images.unsplash.com/photo-1493246507139-91e8fad9978e?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80",
      "https://images.unsplash.com/photo-1518548419970-58e3b4079ab2?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80"
    ],
    description: "How to explore Bali for two weeks without breaking the bank. This itinerary covers rice terraces, beaches, temples, and local food spots that give you the authentic Bali experience for less than $50/day.",
    likesCount: 352,
    commentsCount: 27,
    createdAt: "2025-04-08T09:15:00Z",
    tags: ["bali", "indonesia", "budgettravel", "backpacking"],
    difficulty: "Moderate",
    tripType: "Beach & Culture",
    budget: "$"
  },
  {
    id: 103,
    user: sampleUsers[2],
    title: "Island Hopping in the Greek Islands",
    destination: "Santorini, Greece",
    duration: "10 days",
    images: [
      "https://images.unsplash.com/photo-1490077476659-095159692ab5?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80",
      "https://images.unsplash.com/photo-1601392288329-c10a77decec0?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80"
    ],
    description: "The ultimate Greek island-hopping itinerary. Starting in Athens, then visiting Santorini, Mykonos, and Naxos. Includes where to stay, best beaches, restaurants, and transportation tips between islands.",
    likesCount: 531,
    commentsCount: 59,
    createdAt: "2025-04-05T18:45:00Z",
    tags: ["greece", "islands", "santorini", "mediterranean"],
    difficulty: "Easy",
    tripType: "Island Hopping",
    budget: "$$"
  },
  {
    id: 104,
    user: sampleUsers[3],
    title: "Japan in Cherry Blossom Season",
    destination: "Tokyo, Japan",
    duration: "12 days",
    images: [
      "https://images.unsplash.com/photo-1542513217-0b0eedf7005d?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80",
      "https://images.unsplash.com/photo-1578637387939-43c525550085?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80",
      "https://images.unsplash.com/photo-1545569341-9eb8b30979d9?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80"
    ],
    description: "A comprehensive 12-day Japan itinerary during cherry blossom season. Tokyo-Kyoto-Osaka route with day trips to Nara and Hakone. Includes best viewing spots for sakura and cultural experiences.",
    likesCount: 427,
    commentsCount: 38,
    createdAt: "2025-04-01T12:20:00Z",
    tags: ["japan", "cherryblossom", "tokyo", "kyoto"],
    difficulty: "Moderate",
    tripType: "Cultural",
    budget: "$$$"
  },
  {
    id: 105,
    user: sampleUsers[0],
    title: "NYC Long Weekend: Local's Guide",
    destination: "New York, USA",
    duration: "4 days",
    images: [
      "https://images.unsplash.com/photo-1565861143194-7561b0d62925?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80",
      "https://images.unsplash.com/photo-1601927061917-f95e97c9a53f?ixlib=rb-1.2.1&auto=format&fit=crop&w=1000&q=80"
    ],
    description: "Skip the tourist traps and experience NYC like a local with this 4-day itinerary. Covers Manhattan highlights but also takes you to cool neighborhoods in Brooklyn and Queens that most visitors miss.",
    likesCount: 318,
    commentsCount: 45,
    createdAt: "2025-03-27T22:10:00Z",
    tags: ["nyc", "newyork", "cityguide", "weekend"],
    difficulty: "Easy",
    tripType: "Urban Exploration",
    budget: "$$$"
  }
];