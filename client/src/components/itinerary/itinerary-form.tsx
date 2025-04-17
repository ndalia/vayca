import { useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";
import { useMutation } from "@tanstack/react-query";
import { apiRequest } from "@/lib/queryClient";
import { useToast } from "@/hooks/use-toast";
import { Form, FormControl, FormField, FormItem, FormLabel, FormMessage } from "@/components/ui/form";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { PlusCircle, Save, Send } from "lucide-react";
import { DayForm } from "./day-form";

// Extend the insert schema with validation
const itinerarySchema = z.object({
  userId: z.number(),
  title: z.string().min(3, { message: "Title must be at least 3 characters long" }).max(100),
  destination: z.string().min(2, { message: "Destination is required" }),
  duration: z.string().min(1, { message: "Duration is required" }),
  description: z.string().min(10, { message: "Description must be at least 10 characters long" }).max(500),
  coverImage: z.string().optional(),
  tags: z.array(z.string()).optional()
});

type ItineraryFormValues = z.infer<typeof itinerarySchema>;

// Type for Day form data
export interface DayFormData {
  dayNumber: number;
  title: string;
  activities: Array<{
    title: string;
    time: string;
    description: string;
    order: number;
  }>;
}

interface ItineraryFormProps {
  userId: number;
  onSuccess?: () => void;
}

export function ItineraryForm({ userId, onSuccess }: ItineraryFormProps) {
  const { toast } = useToast();
  const [days, setDays] = useState<DayFormData[]>([
    { dayNumber: 1, title: "", activities: [{ title: "", time: "Morning", description: "", order: 1 }] }
  ]);

  const form = useForm<ItineraryFormValues>({
    resolver: zodResolver(itinerarySchema),
    defaultValues: {
      userId: userId,
      title: "",
      destination: "",
      duration: "Weekend Trip (1-3 days)",
      description: "",
      coverImage: "",
      tags: []
    }
  });

  const createItineraryMutation = useMutation({
    mutationFn: async (data: ItineraryFormValues) => {
      const response = await apiRequest("POST", "/api/itineraries", data);
      return response.json();
    },
    onSuccess: async (data) => {
      // Create all days
      for (const day of days) {
        try {
          const dayResponse = await apiRequest("POST", `/api/itineraries/${data.id}/days`, {
            itineraryId: data.id,
            dayNumber: day.dayNumber,
            title: day.title || `Day ${day.dayNumber}`
          });
          const dayData = await dayResponse.json();
          
          // Create all activities for this day
          for (const activity of day.activities) {
            await apiRequest("POST", `/api/days/${dayData.id}/activities`, {
              ...activity,
              dayId: dayData.id
            });
          }
        } catch (error) {
          console.error("Error creating day:", error);
        }
      }
      
      toast({
        title: "Itinerary created!",
        description: "Your itinerary has been successfully published."
      });

      if (onSuccess) {
        onSuccess();
      }
    },
    onError: (error) => {
      toast({
        title: "Error",
        description: "Failed to create itinerary. Please try again.",
        variant: "destructive"
      });
      console.error("Error creating itinerary:", error);
    }
  });

  function onSubmit(data: ItineraryFormValues) {
    // Check if all days have titles
    const validDays = days.every(day => day.title.trim() !== "");
    
    if (!validDays) {
      toast({
        title: "Error",
        description: "Please provide a title for each day in your itinerary.",
        variant: "destructive"
      });
      return;
    }

    // If no cover image is provided, use a default one
    if (!data.coverImage) {
      data.coverImage = "https://images.unsplash.com/photo-1476514525535-07fb3b4ae5f1?ixlib=rb-1.2.1&auto=format&fit=crop&w=800&q=80";
    }

    createItineraryMutation.mutate(data);
  }

  const addDay = () => {
    setDays([...days, { 
      dayNumber: days.length + 1, 
      title: "", 
      activities: [{ title: "", time: "Morning", description: "", order: 1 }] 
    }]);
  };

  const updateDay = (index: number, updatedDay: DayFormData) => {
    const newDays = [...days];
    newDays[index] = updatedDay;
    setDays(newDays);
  };

  const removeDay = (index: number) => {
    if (days.length === 1) {
      toast({
        title: "Cannot remove",
        description: "Your itinerary must have at least one day.",
        variant: "destructive"
      });
      return;
    }

    const newDays = days.filter((_, i) => i !== index);
    // Update day numbers
    const updatedDays = newDays.map((day, i) => ({
      ...day,
      dayNumber: i + 1
    }));
    setDays(updatedDays);
  };

  return (
    <div className="bg-white shadow overflow-hidden sm:rounded-lg">
      <div className="px-4 py-5 border-b border-gray-200 sm:px-6">
        <h3 className="text-lg leading-6 font-medium text-gray-900">
          New Itinerary
        </h3>
        <p className="mt-1 text-sm text-gray-500">
          Create a detailed plan for your upcoming adventure
        </p>
      </div>
      
      <Form {...form}>
        <form onSubmit={form.handleSubmit(onSubmit)}>
          <div className="px-4 py-5 sm:p-6">
            <div className="grid grid-cols-1 gap-y-6 gap-x-4 sm:grid-cols-6">
              <FormField
                control={form.control}
                name="title"
                render={({ field }) => (
                  <FormItem className="sm:col-span-6">
                    <FormLabel>Title</FormLabel>
                    <FormControl>
                      <Input placeholder="Weekend in Barcelona..." {...field} />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />

              <FormField
                control={form.control}
                name="destination"
                render={({ field }) => (
                  <FormItem className="sm:col-span-3">
                    <FormLabel>Destination</FormLabel>
                    <FormControl>
                      <Input placeholder="City, Country" {...field} />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />

              <FormField
                control={form.control}
                name="duration"
                render={({ field }) => (
                  <FormItem className="sm:col-span-3">
                    <FormLabel>Duration</FormLabel>
                    <Select
                      onValueChange={field.onChange}
                      defaultValue={field.value}
                    >
                      <FormControl>
                        <SelectTrigger>
                          <SelectValue placeholder="Select duration" />
                        </SelectTrigger>
                      </FormControl>
                      <SelectContent>
                        <SelectItem value="Weekend Trip (1-3 days)">Weekend Trip (1-3 days)</SelectItem>
                        <SelectItem value="Short Vacation (4-7 days)">Short Vacation (4-7 days)</SelectItem>
                        <SelectItem value="Extended Stay (1-2 weeks)">Extended Stay (1-2 weeks)</SelectItem>
                        <SelectItem value="Long Journey (2+ weeks)">Long Journey (2+ weeks)</SelectItem>
                      </SelectContent>
                    </Select>
                    <FormMessage />
                  </FormItem>
                )}
              />

              <FormField
                control={form.control}
                name="description"
                render={({ field }) => (
                  <FormItem className="sm:col-span-6">
                    <FormLabel>Description</FormLabel>
                    <FormControl>
                      <Textarea
                        placeholder="Brief description of your trip..."
                        className="resize-none"
                        rows={3}
                        {...field}
                      />
                    </FormControl>
                    <p className="text-sm text-gray-500">
                      Brief description of your itinerary. Include what makes it special.
                    </p>
                    <FormMessage />
                  </FormItem>
                )}
              />

              <FormField
                control={form.control}
                name="coverImage"
                render={({ field }) => (
                  <FormItem className="sm:col-span-6">
                    <FormLabel>Cover Image URL</FormLabel>
                    <FormControl>
                      <Input
                        placeholder="https://example.com/image.jpg"
                        {...field}
                      />
                    </FormControl>
                    <p className="text-sm text-gray-500">
                      Enter the URL of an image that represents your itinerary. If left empty, a default image will be used.
                    </p>
                    <FormMessage />
                  </FormItem>
                )}
              />
            </div>

            <div className="mt-8">
              <h4 className="text-lg font-medium text-gray-900">Itinerary Days</h4>

              {days.map((day, index) => (
                <DayForm
                  key={index}
                  day={day}
                  onChange={(updatedDay) => updateDay(index, updatedDay)}
                  onRemove={() => removeDay(index)}
                />
              ))}
              
              <Button
                type="button"
                variant="outline"
                className="mt-4"
                onClick={addDay}
              >
                <PlusCircle className="h-4 w-4 mr-2" />
                Add Another Day
              </Button>
            </div>

            <div className="mt-8 flex justify-end">
              <Button
                type="button"
                variant="outline"
                className="mr-3"
                disabled={createItineraryMutation.isPending}
              >
                <Save className="h-4 w-4 mr-2" />
                Save as Draft
              </Button>
              <Button
                type="submit"
                disabled={createItineraryMutation.isPending}
              >
                <Send className="h-4 w-4 mr-2" />
                {createItineraryMutation.isPending ? "Creating..." : "Create Itinerary"}
              </Button>
            </div>
          </div>
        </form>
      </Form>
    </div>
  );
}
