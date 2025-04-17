import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Navbar } from "@/components/layout/navbar";
import { Footer } from "@/components/layout/footer";
import { UserCard } from "@/components/user-card";
import { ItineraryCard } from "@/components/itinerary-card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { communityMembers, sampleItineraries } from "@/lib/map-utils";
import { Search, Users, Globe } from "lucide-react";

export default function Community() {
  const [searchTerm, setSearchTerm] = useState("");
  
  // Mock user for development
  const user = {
    id: 1,
    name: "Sarah Thompson",
    email: "sarah@example.com",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80"
  };

  const { data: users, isLoading: isLoadingUsers } = useQuery({
    queryKey: ['/api/users'],
    enabled: false, // Disable real API call for now
  });

  const { data: trendingItineraries, isLoading: isLoadingItineraries } = useQuery({
    queryKey: ['/api/itineraries/trending'],
    enabled: false, // Disable real API call for now
  });

  // Filter community members based on search
  const filteredMembers = communityMembers.filter(member => {
    if (searchTerm === "") return true;
    
    return (
      member.name.toLowerCase().includes(searchTerm.toLowerCase()) ||
      member.location.toLowerCase().includes(searchTerm.toLowerCase())
    );
  });

  return (
    <div className="min-h-screen flex flex-col bg-gray-50">
      <Navbar user={user} />
      
      <main className="flex-grow">
        {/* Hero Section */}
        <section className="relative bg-gray-900 text-white">
          <div className="absolute inset-0 overflow-hidden">
            <img 
              src="https://images.unsplash.com/photo-1527631746610-bca00a040d60?ixlib=rb-1.2.1&auto=format&fit=crop&w=1350&q=80" 
              alt="People traveling together" 
              className="w-full h-full object-cover opacity-60" 
            />
          </div>
          <div className="relative max-w-7xl mx-auto py-16 px-4 sm:py-24 sm:px-6 lg:px-8">
            <h1 className="text-4xl font-extrabold tracking-tight font-serif sm:text-5xl lg:text-6xl">
              Travel Community
            </h1>
            <p className="mt-6 text-xl max-w-3xl">
              Connect with fellow travelers, share experiences, and get inspired by their journeys
            </p>
            <div className="mt-10 max-w-xl">
              <div className="bg-white rounded-lg shadow-xl overflow-hidden">
                <div className="p-4">
                  <div className="relative">
                    <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                      <Search className="h-5 w-5 text-gray-400" />
                    </div>
                    <Input 
                      className="pl-10" 
                      placeholder="Search travelers..." 
                      value={searchTerm}
                      onChange={(e) => setSearchTerm(e.target.value)}
                    />
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>
        
        {/* Community Tabs Section */}
        <section className="py-12 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <Tabs defaultValue="travelers" className="mb-8">
            <TabsList className="w-full max-w-md grid grid-cols-2">
              <TabsTrigger value="travelers">Travelers</TabsTrigger>
              <TabsTrigger value="trending">Trending Itineraries</TabsTrigger>
            </TabsList>
            
            <TabsContent value="travelers" className="mt-6">
              <div className="mb-6">
                <h2 className="text-2xl font-serif font-bold text-gray-900">Connect with Travelers</h2>
                <p className="mt-2 text-gray-600">Discover travel enthusiasts from around the world</p>
              </div>
              
              <div className="grid gap-6 grid-cols-1 md:grid-cols-2 lg:grid-cols-3">
                {isLoadingUsers ? (
                  Array(6).fill(0).map((_, i) => (
                    <Card key={i} className="overflow-hidden">
                      <CardContent className="p-6">
                        <div className="flex items-center">
                          <Skeleton className="h-16 w-16 rounded-full" />
                          <div className="ml-4">
                            <Skeleton className="h-5 w-32 mb-2" />
                            <Skeleton className="h-4 w-24 mb-1" />
                            <Skeleton className="h-4 w-20" />
                          </div>
                        </div>
                      </CardContent>
                      <div className="border-t border-gray-200 bg-gray-50 px-6 py-4">
                        <Skeleton className="h-4 w-full mb-3" />
                        <Skeleton className="h-9 w-full" />
                      </div>
                    </Card>
                  ))
                ) : filteredMembers.length > 0 ? (
                  filteredMembers.map(member => (
                    <UserCard
                      key={member.id}
                      id={member.id}
                      name={member.name}
                      location={member.location}
                      tripsCount={member.tripsCount}
                      profileImage={member.profileImage}
                      topDestinations={member.topDestinations}
                    />
                  ))
                ) : (
                  <div className="col-span-full text-center py-12">
                    <Users className="h-12 w-12 text-gray-400 mx-auto mb-4" />
                    <h3 className="text-lg font-medium text-gray-900 mb-2">No travelers found</h3>
                    <p className="text-gray-500">Try adjusting your search criteria</p>
                  </div>
                )}
              </div>
              
              <div className="mt-10 text-center">
                <Button variant="outline">Load More</Button>
              </div>
            </TabsContent>
            
            <TabsContent value="trending" className="mt-6">
              <div className="mb-6">
                <h2 className="text-2xl font-serif font-bold text-gray-900">Trending Itineraries</h2>
                <p className="mt-2 text-gray-600">Popular travel plans shared by the community</p>
              </div>
              
              <div className="grid gap-6 grid-cols-1 md:grid-cols-2 lg:grid-cols-3">
                {isLoadingItineraries ? (
                  Array(3).fill(0).map((_, i) => (
                    <div key={i} className="flex flex-col rounded-lg shadow-lg overflow-hidden">
                      <Skeleton className="h-48 w-full" />
                      <div className="flex-1 bg-white p-6 flex flex-col justify-between">
                        <div className="flex-1">
                          <Skeleton className="h-4 w-20 mb-2" />
                          <Skeleton className="h-6 w-3/4 mb-3" />
                          <Skeleton className="h-4 w-full mb-2" />
                          <Skeleton className="h-4 w-full mb-2" />
                          <Skeleton className="h-4 w-2/3" />
                        </div>
                        <div className="mt-6 flex items-center">
                          <Skeleton className="h-10 w-10 rounded-full" />
                          <div className="ml-3 flex-1">
                            <Skeleton className="h-4 w-24 mb-1" />
                            <Skeleton className="h-3 w-32" />
                          </div>
                        </div>
                      </div>
                    </div>
                  ))
                ) : (
                  sampleItineraries
                    .sort((a, b) => b.viewCount - a.viewCount)
                    .map(itinerary => (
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
                    ))
                )}
              </div>
              
              <div className="mt-10 text-center">
                <Button variant="outline">View All Trending</Button>
              </div>
            </TabsContent>
          </Tabs>
        </section>
        
        {/* Travel Tips Section */}
        <section className="py-12 bg-white">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
            <div className="text-center mb-10">
              <h2 className="text-3xl font-serif font-bold text-gray-900">Community Features</h2>
              <p className="mt-2 text-gray-600">Discover all the ways to connect with fellow travelers</p>
            </div>
            
            <div className="grid gap-8 grid-cols-1 md:grid-cols-3">
              <Card>
                <CardContent className="pt-6">
                  <div className="text-center">
                    <div className="h-12 w-12 bg-primary-50 text-primary rounded-full flex items-center justify-center mx-auto mb-4">
                      <Users className="h-6 w-6" />
                    </div>
                    <h3 className="text-lg font-medium text-gray-900 mb-2">Travel Buddies</h3>
                    <p className="text-gray-500">
                      Find companions for your next trip. Connect with like-minded travelers heading to the same destination.
                    </p>
                    <Button variant="link" className="mt-4">
                      Learn More
                    </Button>
                  </div>
                </CardContent>
              </Card>
              
              <Card>
                <CardContent className="pt-6">
                  <div className="text-center">
                    <div className="h-12 w-12 bg-primary-50 text-primary rounded-full flex items-center justify-center mx-auto mb-4">
                      <Globe className="h-6 w-6" />
                    </div>
                    <h3 className="text-lg font-medium text-gray-900 mb-2">Local Guides</h3>
                    <p className="text-gray-500">
                      Get insider tips from locals who know their city best. Discover hidden gems and authentic experiences.
                    </p>
                    <Button variant="link" className="mt-4">
                      Find Guides
                    </Button>
                  </div>
                </CardContent>
              </Card>
              
              <Card>
                <CardContent className="pt-6">
                  <div className="text-center">
                    <div className="h-12 w-12 bg-primary-50 text-primary rounded-full flex items-center justify-center mx-auto mb-4">
                      <svg xmlns="http://www.w3.org/2000/svg" className="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M7 8h10M7 12h4m1 8l-4-4H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-3l-4 4z" />
                      </svg>
                    </div>
                    <h3 className="text-lg font-medium text-gray-900 mb-2">Travel Forums</h3>
                    <p className="text-gray-500">
                      Ask questions, share experiences, and get advice from our global community of travelers.
                    </p>
                    <Button variant="link" className="mt-4">
                      Join Discussions
                    </Button>
                  </div>
                </CardContent>
              </Card>
            </div>
          </div>
        </section>
      </main>
      
      <Footer />
    </div>
  );
}
