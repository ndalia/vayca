import { useState } from "react";
import { useParams, Link } from "wouter";
import { useQuery } from "@tanstack/react-query";
import { Navbar } from "@/components/layout/navbar";
import { Footer } from "@/components/layout/footer";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { ItineraryCard } from "@/components/itinerary-card";
import { sampleItineraries } from "@/lib/map-utils";
import { 
  CalendarIcon, 
  MapPinIcon, 
  ClockIcon, 
  StarIcon, 
  EyeIcon, 
  BookmarkIcon, 
  ShareIcon, 
  ThumbsUpIcon,
  HeartIcon,
  MessageSquareIcon
} from "lucide-react";

export default function ItineraryDetail() {
  const { id } = useParams();
  const itineraryId = parseInt(id || "1");
  const [bookmarked, setBookmarked] = useState(false);
  const [liked, setLiked] = useState(false);
  
  // Mock user for development
  const user = {
    id: 1,
    name: "Sarah Thompson",
    email: "sarah@example.com",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  };

  // Find the itinerary from sample data
  const itinerary = sampleItineraries.find(item => item.id === itineraryId) || sampleItineraries[0];

  const { data, isLoading } = useQuery({
    queryKey: [`/api/itineraries/${itineraryId}`],
    enabled: false, // Disable real API call for now
  });

  // Mocked data for itinerary days
  const itineraryDays = [
    {
      id: 1,
      dayNumber: 1,
      title: "Arrival & City Exploration",
      activities: [
        {
          id: 1,
          title: "Check-in at Hotel",
          time: "Morning",
          description: "Arrive at the hotel and check-in. Take some time to rest and prepare for the day."
        },
        {
          id: 2,
          title: "Local Lunch",
          time: "Afternoon",
          description: "Try authentic local cuisine at a popular restaurant in the city center."
        },
        {
          id: 3,
          title: "Walking Tour",
          time: "Afternoon",
          description: "Take a guided walking tour of the main historical sites in the city center."
        },
        {
          id: 4,
          title: "Dinner with a View",
          time: "Evening",
          description: "Enjoy dinner at a restaurant with panoramic views of the city."
        }
      ]
    },
    {
      id: 2,
      dayNumber: 2,
      title: "Nature & Adventure",
      activities: [
        {
          id: 5,
          title: "Hiking Excursion",
          time: "Morning",
          description: "Early morning hike to witness the sunrise from a scenic viewpoint."
        },
        {
          id: 6,
          title: "Picnic Lunch",
          time: "Afternoon",
          description: "Enjoy a picnic lunch surrounded by beautiful nature."
        },
        {
          id: 7,
          title: "Water Activities",
          time: "Afternoon",
          description: "Choose from kayaking, paddle boarding, or swimming in the crystal clear waters."
        },
        {
          id: 8,
          title: "Campfire Dinner",
          time: "Evening",
          description: "Experience a traditional barbecue dinner by the campfire under the stars."
        }
      ]
    },
    {
      id: 3,
      dayNumber: 3,
      title: "Cultural Immersion",
      activities: [
        {
          id: 9,
          title: "Museum Visit",
          time: "Morning",
          description: "Explore the national museum to learn about the local history and culture."
        },
        {
          id: 10,
          title: "Artisan Workshop",
          time: "Afternoon",
          description: "Participate in a hands-on workshop to learn traditional crafts from local artisans."
        },
        {
          id: 11,
          title: "Cultural Show",
          time: "Evening",
          description: "Attend a cultural performance featuring traditional music and dance."
        }
      ]
    }
  ];
  
  // Related itineraries - show other itineraries excluding the current one
  const relatedItineraries = sampleItineraries.filter(item => item.id !== itineraryId);

  return (
    <div className="min-h-screen flex flex-col bg-gray-50">
      <Navbar user={user} />
      
      <main className="flex-grow">
        {/* Hero Section */}
        <section className="relative bg-gray-900 text-white">
          <div className="absolute inset-0 overflow-hidden">
            <img 
              src={itinerary.coverImage} 
              alt={itinerary.title} 
              className="w-full h-full object-cover opacity-70" 
            />
          </div>
          <div className="relative max-w-7xl mx-auto py-16 px-4 sm:py-24 sm:px-6 lg:px-8">
            <div className="max-w-3xl">
              <Badge className={`${
                itinerary.categoryColor === 'green' ? 'bg-green-100 text-green-800' :
                itinerary.categoryColor === 'blue' ? 'bg-blue-100 text-blue-800' :
                itinerary.categoryColor === 'pink' ? 'bg-pink-100 text-pink-800' :
                'bg-purple-100 text-purple-800'
              }`}>
                {itinerary.category}
              </Badge>
              
              <h1 className="mt-2 text-4xl font-extrabold tracking-tight font-serif sm:text-5xl lg:text-6xl">
                {itinerary.title}
              </h1>
              
              <p className="mt-4 text-xl">
                {itinerary.description}
              </p>
              
              <div className="mt-6 flex flex-wrap items-center gap-6">
                <div className="flex items-center">
                  <MapPinIcon className="h-5 w-5 mr-2" />
                  <span>{itinerary.destination}</span>
                </div>
                <div className="flex items-center">
                  <CalendarIcon className="h-5 w-5 mr-2" />
                  <span>{itinerary.duration}</span>
                </div>
                <div className="flex items-center">
                  <StarIcon className="h-5 w-5 text-amber-400 fill-amber-400 mr-1" />
                  <span>{itinerary.rating.toFixed(1)} Rating</span>
                </div>
                <div className="flex items-center">
                  <EyeIcon className="h-5 w-5 mr-2" />
                  <span>{itinerary.viewCount.toLocaleString()} Views</span>
                </div>
              </div>
              
              <div className="mt-8 flex items-center">
                <Avatar className="h-12 w-12 border-2 border-white">
                  <AvatarImage src={itinerary.user.profileImage} alt={itinerary.user.name} />
                  <AvatarFallback>{itinerary.user.name.charAt(0)}</AvatarFallback>
                </Avatar>
                <div className="ml-4">
                  <Link href={`/profile/${itinerary.user.id}`}>
                    <a className="text-lg font-semibold hover:underline">{itinerary.user.name}</a>
                  </Link>
                  <p className="text-sm opacity-80">Created {itinerary.createdAt}</p>
                </div>
              </div>
            </div>
          </div>
        </section>
        
        {/* Actions Bar */}
        <section className="bg-white border-b border-gray-200 sticky top-16 z-10">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
            <div className="flex items-center justify-between h-16">
              <div className="flex items-center space-x-4">
                <Button 
                  variant={liked ? "default" : "outline"} 
                  size="sm" 
                  className="gap-2"
                  onClick={() => setLiked(!liked)}
                >
                  {liked ? <HeartIcon className="h-4 w-4 fill-white" /> : <ThumbsUpIcon className="h-4 w-4" />}
                  {liked ? "Liked" : "Like"}
                </Button>
                <Button 
                  variant={bookmarked ? "default" : "outline"} 
                  size="sm" 
                  className="gap-2"
                  onClick={() => setBookmarked(!bookmarked)}
                >
                  <BookmarkIcon className={`h-4 w-4 ${bookmarked ? "fill-white" : ""}`} />
                  {bookmarked ? "Saved" : "Save"}
                </Button>
                <Button variant="outline" size="sm" className="gap-2">
                  <ShareIcon className="h-4 w-4" />
                  Share
                </Button>
              </div>
              <div>
                <Button variant="link" size="sm">
                  <MessageSquareIcon className="h-4 w-4 mr-2" />
                  Leave a Comment
                </Button>
              </div>
            </div>
          </div>
        </section>
        
        {/* Itinerary Details */}
        <section className="py-12 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-8">
            {/* Sidebar */}
            <div className="lg:col-span-1 space-y-8">
              <Card>
                <CardHeader>
                  <CardTitle>Itinerary Overview</CardTitle>
                </CardHeader>
                <CardContent className="space-y-4">
                  <div>
                    <h3 className="font-medium text-gray-900 mb-1">Duration</h3>
                    <div className="flex items-center text-gray-600">
                      <ClockIcon className="h-4 w-4 mr-2" />
                      <span>{itinerary.duration}</span>
                    </div>
                  </div>
                  
                  <div>
                    <h3 className="font-medium text-gray-900 mb-1">Destination</h3>
                    <div className="flex items-center text-gray-600">
                      <MapPinIcon className="h-4 w-4 mr-2" />
                      <span>{itinerary.destination}</span>
                    </div>
                  </div>
                  
                  <div>
                    <h3 className="font-medium text-gray-900 mb-1">Best Time to Visit</h3>
                    <div className="flex items-center text-gray-600">
                      <CalendarIcon className="h-4 w-4 mr-2" />
                      <span>May to September</span>
                    </div>
                  </div>
                  
                  <div>
                    <h3 className="font-medium text-gray-900 mb-1">Tags</h3>
                    <div className="flex flex-wrap gap-2 mt-2">
                      <Badge variant="secondary">Adventure</Badge>
                      <Badge variant="secondary">Nature</Badge>
                      <Badge variant="secondary">Hiking</Badge>
                      <Badge variant="secondary">Photography</Badge>
                    </div>
                  </div>
                </CardContent>
              </Card>
              
              <Card>
                <CardHeader>
                  <CardTitle>Cost Estimate</CardTitle>
                  <CardDescription>
                    Approximate costs for this trip
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  <div className="space-y-3">
                    <div className="flex justify-between">
                      <span className="text-gray-600">Accommodation</span>
                      <span className="font-medium">$800 - $1,200</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-gray-600">Food</span>
                      <span className="font-medium">$300 - $500</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-gray-600">Activities</span>
                      <span className="font-medium">$200 - $400</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-gray-600">Transportation</span>
                      <span className="font-medium">$150 - $300</span>
                    </div>
                    <div className="pt-3 border-t border-gray-200 flex justify-between">
                      <span className="font-semibold">Total</span>
                      <span className="font-semibold">$1,450 - $2,400</span>
                    </div>
                  </div>
                </CardContent>
              </Card>
            </div>
            
            {/* Main Content */}
            <div className="lg:col-span-2">
              <Card>
                <CardHeader>
                  <CardTitle>Day by Day Itinerary</CardTitle>
                  <CardDescription>
                    Detailed schedule for each day of your trip
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  <Tabs defaultValue="day-1" className="w-full">
                    <TabsList className="grid grid-cols-3">
                      {itineraryDays.map(day => (
                        <TabsTrigger key={day.id} value={`day-${day.dayNumber}`}>
                          Day {day.dayNumber}
                        </TabsTrigger>
                      ))}
                    </TabsList>
                    
                    {itineraryDays.map(day => (
                      <TabsContent key={day.id} value={`day-${day.dayNumber}`} className="mt-6">
                        <div className="mb-4">
                          <h2 className="text-xl font-bold text-gray-900">{day.title}</h2>
                        </div>
                        
                        <div className="space-y-8">
                          {day.activities.map(activity => (
                            <div key={activity.id} className="relative pl-8 pb-8 border-l border-gray-200 last:border-0 last:pb-0">
                              <div className="absolute left-0 top-0 -translate-x-1/2 w-4 h-4 rounded-full bg-primary"></div>
                              <div>
                                <div className="flex items-center mb-2">
                                  <Badge variant="outline">{activity.time}</Badge>
                                  <h3 className="text-lg font-medium text-gray-900 ml-3">{activity.title}</h3>
                                </div>
                                <p className="text-gray-600">{activity.description}</p>
                              </div>
                            </div>
                          ))}
                        </div>
                      </TabsContent>
                    ))}
                  </Tabs>
                </CardContent>
              </Card>
              
              <Card className="mt-8">
                <CardHeader>
                  <CardTitle>Travel Tips</CardTitle>
                </CardHeader>
                <CardContent>
                  <ul className="space-y-4 list-disc list-inside text-gray-600">
                    <li>Bring comfortable walking shoes as there's a lot of exploration by foot.</li>
                    <li>Pack layers of clothing as temperatures can vary throughout the day.</li>
                    <li>Don't forget your camera for the incredible scenery.</li>
                    <li>Try to learn a few basic phrases in the local language - it goes a long way!</li>
                    <li>Make restaurant reservations in advance, especially during peak season.</li>
                  </ul>
                </CardContent>
              </Card>
            </div>
          </div>
        </section>
        
        {/* Related Itineraries */}
        <section className="py-12 bg-white">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
            <h2 className="text-2xl font-serif font-bold text-gray-900 mb-8">You Might Also Like</h2>
            
            <div className="grid gap-8 md:grid-cols-2 lg:grid-cols-3">
              {relatedItineraries.slice(0, 3).map(itinerary => (
                <ItineraryCard
                  key={itinerary.id}
                  id={itinerary.id}
                  title={itinerary.title}
                  destination={itinerary.destination}
                  description={itinerary.description}
                  coverImage={itinerary.coverImage}
                  user={itinerary.user}
                  rating={itinerary.rating}
                  category={itinerary.category}
                  categoryColor={itinerary.categoryColor as any}
                  createdAt={itinerary.createdAt}
                  viewCount={itinerary.viewCount}
                />
              ))}
            </div>
          </div>
        </section>
      </main>
      
      <Footer />
    </div>
  );
}
